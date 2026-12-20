from django.urls import path

from . import views

app_name = 'community'

urlpatterns = [
    path('recipe-book/', views.RecipeBookView.as_view(), name='recipe-book'),
    path('recipe-book/analyses/', views.RecipeBookAnalysesView.as_view(), name='recipe-book-analyses'),
    path('pages/<int:page_id>/bookmark/', views.PageBookmarkView.as_view(), name='page-bookmark'),
    path('feed/', views.FeedView.as_view(), name='feed'),
    path('versions/<int:version_id>/likes/', views.VersionLikeView.as_view(), name='version-likes'),
    path('versions/<int:version_id>/comments/', views.VersionCommentListView.as_view(), name='version-comments'),
    path('search/similar-failures/', views.SimilarFailureSearchView.as_view(), name='similar-failures'),
    path('versions/<int:version_id>/similar/', views.VersionSimilarFailuresView.as_view(), name='version-similar'),
    path('comments/<int:comment_id>/', views.CommentDetailView.as_view(), name='comment-detail'),
]
