from django.urls import path

from . import chat_views, views

app_name = 'ai'

urlpatterns = [
    path('versions/<int:version_id>/analysis/', views.VersionAnalysisView.as_view(), name='version-analysis'),
    path('versions/<int:version_id>/analysis/answers/', views.VersionAnalysisAnswersView.as_view(),
         name='version-analysis-answers'),
    # 베이킹 챗봇 (OVENOTE-108, API 명세 14장)
    path('chat/sessions/', chat_views.ChatSessionListCreateView.as_view(), name='chat-sessions'),
    path('chat/sessions/<int:session_id>/', chat_views.ChatSessionDetailView.as_view(), name='chat-session'),
    path('chat/sessions/<int:session_id>/messages/', chat_views.ChatMessageListCreateView.as_view(),
         name='chat-messages'),
]
