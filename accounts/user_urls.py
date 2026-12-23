from django.urls import path

from . import views

app_name = 'users'

# API 명세 1. 인증 / 회원 중 /users/ 경로
urlpatterns = [
    path('me/', views.MeView.as_view(), name='me'),
    path('me/profile-image/', views.ProfileImageView.as_view(), name='profile_image'),
    path('me/oven/', views.MyOvenView.as_view(), name='my_oven'),
    path('me/baking-profile/', views.MyBakingProfileView.as_view(), name='my_baking_profile'),
    path('<int:user_id>/', views.UserProfileView.as_view(), name='profile'),
    path('<int:user_id>/follow/', views.UserFollowView.as_view(), name='follow'),
    path('<int:user_id>/followers/', views.UserFollowerListView.as_view(), name='followers'),
    path('<int:user_id>/followings/', views.UserFollowingListView.as_view(), name='followings'),
]
