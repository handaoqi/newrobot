from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0096_alter_remotecommand_command_type")]
    operations = [migrations.AddField(
        model_name="patrolroute", name="navigation_strategy",
        field=models.CharField(max_length=32, default="legacy", choices=[
            ("legacy", "现有策略"), ("imu_waypoint_auto", "IMU 航点多源定位")]),
    )]
