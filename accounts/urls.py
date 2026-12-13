from django.urls import path

from . import views

app_name = 'accounts'

# 로그아웃은 OVENOTE-47에서 추가
urlpatterns = [
    path('signup/', views.SignupView.as_view(), name='signup'),
    path('login/', views.LoginView.as_view(), name='login'),
    path('check-email/', views.CheckEmailView.as_view(), name='check_email'),
    path('check-nickname/', views.CheckNicknameView.as_view(), name='check_nickname'),
    path('token/refresh/', views.TokenRefreshView.as_view(), name='token_refresh'),
]
