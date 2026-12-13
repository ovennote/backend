from django.urls import path

from . import views

app_name = 'accounts'

# 회원가입·로그인·로그아웃·중복 확인은 각 서브태스크(OVENOTE-45~47)에서 추가
urlpatterns = [
    path('token/refresh/', views.TokenRefreshView.as_view(), name='token_refresh'),
]
