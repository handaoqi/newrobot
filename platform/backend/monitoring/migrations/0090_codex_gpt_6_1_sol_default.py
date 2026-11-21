from django.db import migrations, models


def update_default_voice_model(apps, schema_editor):
    conversation_state = apps.get_model("monitoring", "DevelopmentConversationState")
    conversation_state.objects.using(schema_editor.connection.alias).filter(
        model="gpt-5.6-terra"
    ).update(model="gpt-6.1-sol")


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0089_allow_navigation_stage_task_events")]

    operations = [
        migrations.AlterField(
            model_name="developmentconversationstate",
            name="model",
            field=models.CharField(default="gpt-6.1-sol", max_length=64),
        ),
        migrations.AlterField(
            model_name="developmenttask",
            name="model",
            field=models.CharField(default="gpt-6.1-sol", max_length=64),
        ),
        migrations.RunPython(update_default_voice_model, migrations.RunPython.noop),
    ]
