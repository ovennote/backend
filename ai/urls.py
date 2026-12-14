from django.urls import path

from . import views

app_name = 'ai'

urlpatterns = [
    path('versions/<int:version_id>/analysis/', views.VersionAnalysisView.as_view(), name='version-analysis'),
    path('versions/<int:version_id>/analysis/answers/', views.VersionAnalysisAnswersView.as_view(),
         name='version-analysis-answers'),
]
