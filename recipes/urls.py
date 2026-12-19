from django.urls import path

from . import views

app_name = 'recipes'

urlpatterns = [
    path('recipes/', views.RecipeListView.as_view(), name='recipe-list'),
    path('recipes/recommended/', views.RecommendedRecipesView.as_view(), name='recipe-recommended'),
    path('recipes/<int:recipe_id>/', views.RecipeDetailView.as_view(), name='recipe-detail'),
]
