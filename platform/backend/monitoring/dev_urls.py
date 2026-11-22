from django.urls import path
from .ssh_views import SshCommandListView, SshSessionListView

from .dev_views import (
    DevelopmentAgentListView,
    DevelopmentConversationDetailView,
    DevelopmentTaskCancelView,
    DevelopmentTaskDetailView,
    DevelopmentTaskListCreateView,
    DevelopmentTerminalView,
    VoiceRecognitionListView,
    development_task_stream,
)


urlpatterns = [
    path("robots/<int:robot_id>/terminal/sessions/", SshSessionListView.as_view()),
    path("robots/<int:robot_id>/terminal/sessions/<uuid:session_id>/commands/", SshCommandListView.as_view()),
    path("robots/<int:robot_id>/terminal/", DevelopmentTerminalView.as_view()),
    path("agents/", DevelopmentAgentListView.as_view()),
    path("voice-recognitions/", VoiceRecognitionListView.as_view()),
    path("conversations/main/", DevelopmentConversationDetailView.as_view()),
    path("tasks/", DevelopmentTaskListCreateView.as_view()),
    path("tasks/<uuid:task_id>/", DevelopmentTaskDetailView.as_view()),
    path("tasks/<uuid:task_id>/cancel/", DevelopmentTaskCancelView.as_view()),
    path("tasks/<uuid:task_id>/stream/", development_task_stream),
]
