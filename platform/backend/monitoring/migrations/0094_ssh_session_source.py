from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0093_ssh_collection_received_at")]

    operations = [
        migrations.AddField("sshsession", "source_ip", models.GenericIPAddressField(blank=True, null=True)),
        migrations.AddField("sshsession", "source_port", models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField("sshsession", "client_program", models.CharField(blank=True, max_length=80)),
        migrations.AddField("sshsession", "source_kind", models.CharField(blank=True, max_length=16)),
    ]
