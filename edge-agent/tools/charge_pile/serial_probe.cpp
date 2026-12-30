#include <cerrno>
#include <chrono>
#include <cstring>
#include <fcntl.h>
#include <iostream>
#include <poll.h>
#include <stdexcept>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

#include "mavlink.h"

using Clock = std::chrono::steady_clock;

class SerialPort {
public:
    explicit SerialPort(const char* path) {
        fd_ = open(path, O_RDWR | O_NOCTTY | O_NONBLOCK);
        if (fd_ < 0) throw std::runtime_error(std::strerror(errno));
        if (ioctl(fd_, TIOCEXCL) < 0 || tcgetattr(fd_, &original_) < 0) {
            close(fd_);
            throw std::runtime_error("cannot exclusively configure serial port");
        }
        auto settings = original_;
        cfmakeraw(&settings);
        settings.c_cflag |= CLOCAL | CREAD;
        settings.c_cflag &= ~CRTSCTS;
        cfsetispeed(&settings, B115200);
        cfsetospeed(&settings, B115200);
        if (tcsetattr(fd_, TCSANOW, &settings) < 0) {
            ioctl(fd_, TIOCNXCL);
            close(fd_);
            throw std::runtime_error("cannot set 115200 8N1");
        }
    }

    ~SerialPort() {
        tcsetattr(fd_, TCSANOW, &original_);
        ioctl(fd_, TIOCNXCL);
        close(fd_);
    }

    int fd() const { return fd_; }

    void send_unknown() const {
        mavlink_message_t message{};
        const uint8_t reserved[8]{};
        mavlink_msg_charge_dog_status_pack(0, 0, &message, 2, reserved);
        uint8_t packet[MAVLINK_MAX_PACKET_LEN];
        const auto length = mavlink_msg_to_send_buffer(packet, &message);
        size_t offset = 0;
        const auto deadline = Clock::now() + std::chrono::seconds(1);
        while (offset < length) {
            auto count = write(fd_, packet + offset, length - offset);
            if (count > 0) {
                offset += static_cast<size_t>(count);
                continue;
            }
            if (count < 0 && errno == EINTR) continue;
            if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)
                && Clock::now() < deadline) {
                pollfd ready{fd_, POLLOUT, 0};
                poll(&ready, 1, 100);
                continue;
            }
            throw std::runtime_error("serial write failed");
        }
    }

private:
    int fd_;
    termios original_{};
};

int main(int argc, char** argv) {
    try {
        if (argc != 3) {
            std::cerr << "usage: charge-pile-serial-probe UART SECONDS\n";
            return 2;
        }
        const int duration = std::stoi(argv[2]);
        if (duration < 1 || duration > 60) throw std::runtime_error("seconds must be 1..60");
        SerialPort serial(argv[1]);
        const auto start = Clock::now();
        const auto deadline = start + std::chrono::seconds(duration);
        auto next_send = start;
        size_t bytes = 0, frames = 0, heartbeats = 0, statuses = 0, sent = 0;
        mavlink_message_t message{};
        mavlink_status_t parser{};
        std::cout << "data probe: 115200 8N1, sending DOG_STATUS_UNKNOWN=2 only" << std::endl;
        while (Clock::now() < deadline) {
            if (Clock::now() >= next_send) {
                serial.send_unknown();
                ++sent;
                next_send = Clock::now() + std::chrono::seconds(1);
            }
            pollfd ready{serial.fd(), POLLIN, 0};
            const auto result = poll(&ready, 1, 100);
            if (result < 0 && errno == EINTR) continue;
            if (result < 0 || (ready.revents & (POLLERR | POLLHUP | POLLNVAL))) {
                throw std::runtime_error("serial read transport failed");
            }
            if (!(ready.revents & POLLIN)) continue;
            uint8_t data[4096];
            auto count = read(serial.fd(), data, sizeof(data));
            if (count < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            if (count < 0) throw std::runtime_error("serial read failed");
            bytes += static_cast<size_t>(count);
            for (ssize_t i = 0; i < count; ++i) {
                if (mavlink_parse_char(MAVLINK_COMM_0, data[i], &message, &parser)
                    != MAVLINK_FRAMING_OK) continue;
                ++frames;
                if (message.msgid == MAVLINK_MSG_ID_HEARTBEAT_CHARGE_PILE) {
                    mavlink_heartbeat_charge_pile_t heartbeat{};
                    mavlink_msg_heartbeat_charge_pile_decode(&message, &heartbeat);
                    ++heartbeats;
                    std::cout << "connected=yes heartbeat=" << heartbeat.count << std::endl;
                } else if (message.msgid == MAVLINK_MSG_ID_CHARGE_PILE_STATUS) {
                    mavlink_charge_pile_status_t status{};
                    mavlink_msg_charge_pile_status_decode(&message, &status);
                    ++statuses;
                    std::cout << "charge pin=" << int(status.charge_pin)
                              << ",c-status=" << int(status.cmin_status)
                              << ",c+status=" << int(status.cplus_status) << std::endl;
                }
            }
        }
        std::cout << "rx_bytes=" << bytes << " valid_frames=" << frames
                  << " heartbeats=" << heartbeats << " statuses=" << statuses
                  << " unknown_states_sent=" << sent << std::endl;
        return heartbeats && statuses ? 0 : 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return 2;
    }
}
