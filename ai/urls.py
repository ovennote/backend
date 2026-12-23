from django.urls import path

from . import chat_views, comparison_views, views

app_name = 'ai'

urlpatterns = [
    path('versions/<int:version_id>/analysis/', views.VersionAnalysisView.as_view(), name='version-analysis'),
    path('versions/<int:version_id>/analysis/answers/', views.VersionAnalysisAnswersView.as_view(),
         name='version-analysis-answers'),
    # 비교 분석 (OVENOTE-158, API 명세 8-2)
    path('pages/<int:page_id>/comparison/', comparison_views.PageComparisonView.as_view(), name='page-comparison'),
    path('pages/<int:page_id>/comparison/visibility/', comparison_views.PageComparisonVisibilityView.as_view(),
         name='page-comparison-visibility'),
    # 베이킹 챗봇 (OVENOTE-108, API 명세 14장)
    path('chat/sessions/', chat_views.ChatSessionListCreateView.as_view(), name='chat-sessions'),
    path('chat/sessions/<int:session_id>/', chat_views.ChatSessionDetailView.as_view(), name='chat-session'),
    path('chat/sessions/<int:session_id>/save/', chat_views.ChatSessionSaveView.as_view(), name='chat-session-save'),
    path('chat/sessions/<int:session_id>/record-draft/', chat_views.ChatRecordDraftView.as_view(),
         name='chat-record-draft'),
    path('chat/sessions/<int:session_id>/record-page/', chat_views.ChatRecordPageView.as_view(),
         name='chat-record-page'),
    path('chat/sessions/<int:session_id>/messages/', chat_views.ChatMessageListCreateView.as_view(),
         name='chat-messages'),
]
