from django.urls import path

from . import views

app_name = 'dashboard'

urlpatterns = [
    path('dashboard/', views.DashboardView.as_view(), name='dashboard'),
    path('users/me/versions/', views.MyVersionListView.as_view(), name='my-version-list'),
]
