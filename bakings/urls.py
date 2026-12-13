from django.urls import path

from . import views

app_name = 'bakings'

urlpatterns = [
    path('menus/', views.MenuListView.as_view(), name='menu-list'),
    path('pages/', views.PageCreateView.as_view(), name='page-create'),
    path('pages/<int:page_id>/', views.PageDetailView.as_view(), name='page-detail'),
    path('users/me/pages/', views.MyPageListView.as_view(), name='my-page-list'),
]
