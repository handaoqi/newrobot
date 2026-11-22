from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Robot
from .services.ssh_activity_service import (
    RETENTION, collection_status, page_number, paginated, recent_sessions, serialize_session,
)


class SshSessionListView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        mode = request.query_params.get("view", "online")
        if mode not in {"online", "history"}:
            raise ValidationError({"view": "请选择 online 或 history"})
        sessions = recent_sessions(robot)
        if mode == "online":
            sessions = sessions.filter(ended_at__isnull=True)
        return Response({
            **collection_status(robot),
            **paginated(sessions.order_by("-started_at", "id"), page_number(request), serialize_session),
        })


class SshCommandListView(APIView):
    def get(self, request, robot_id, session_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        session = get_object_or_404(recent_sessions(robot), pk=session_id)
        commands = session.commands.filter(occurred_at__gte=timezone.now() - RETENTION)
        return Response({
            "session": serialize_session(session),
            **paginated(commands.order_by("-occurred_at", "-id"), page_number(request), lambda item: {
                "id": str(item.pk), "occurred_at": item.occurred_at, "text": item.text,
            }),
        })
