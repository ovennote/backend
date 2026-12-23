from django.urls import path

from . import views

app_name = 'bakings'

urlpatterns = [
    path('menus/', views.MenuListView.as_view(), name='menu-list'),
    path('menus/<int:menu_id>/symptoms/', views.MenuSymptomListView.as_view(), name='menu-symptoms'),
    path('symptoms/', views.SymptomListView.as_view(), name='symptom-list'),
    path('pages/', views.PageCreateView.as_view(), name='page-create'),
    path('pages/<int:page_id>/', views.PageDetailView.as_view(), name='page-detail'),
    path('pages/<int:page_id>/cover/', views.PageCoverView.as_view(), name='page-cover'),
    path('pages/<int:page_id>/versions/', views.PageVersionCreateView.as_view(), name='version-create'),
    path('pages/<int:page_id>/compare/', views.PageCompareView.as_view(), name='page-compare'),
    path('versions/<int:version_id>/', views.VersionDetailView.as_view(), name='version-detail'),
    path('versions/<int:version_id>/fork/', views.VersionForkView.as_view(), name='version-fork'),
    path('versions/<int:version_id>/forks/', views.VersionForkListView.as_view(), name='version-forks'),
    path('versions/<int:version_id>/visibility/', views.VersionVisibilityView.as_view(),
         name='version-visibility'),
    path('images/', views.ImageUploadView.as_view(), name='image-upload'),
    path('weather/current/', views.WeatherCurrentView.as_view(), name='weather-current'),
    path('users/me/pages/', views.MyPageListView.as_view(), name='my-page-list'),
    path('users/<int:user_id>/pages/', views.UserPageListView.as_view(), name='user-page-list'),
]
