from django.urls import path

from . import views

app_name = 'accounts'

urlpatterns = [
    path('signup/', views.SignupView.as_view(), name='signup'),
    path('login/', views.LoginView.as_view(), name='login'),
    path('logout/', views.LogoutView.as_view(), name='logout'),
    path('check-email/', views.CheckEmailView.as_view(), name='check_email'),
    path('check-nickname/', views.CheckNicknameView.as_view(), name='check_nickname'),
    path('token/refresh/', views.TokenRefreshView.as_view(), name='token_refresh'),
]
