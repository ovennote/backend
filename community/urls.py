from django.urls import path

from . import views

app_name = 'community'

urlpatterns = [
    path('recipe-book/', views.RecipeBookView.as_view(), name='recipe-book'),
    path('pages/<int:page_id>/bookmark/', views.PageBookmarkView.as_view(), name='page-bookmark'),
]
