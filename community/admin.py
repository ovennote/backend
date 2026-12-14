from django.contrib import admin

from .models import Bookmark, Comment, Like


@admin.register(Bookmark)
class BookmarkAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'page', 'created_at']
    list_select_related = ['user', 'page']
    raw_id_fields = ['user', 'page']


@admin.register(Like)
class LikeAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'version', 'created_at']
    list_select_related = ['user', 'version']
    raw_id_fields = ['user', 'version']


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'version', 'content', 'created_at']
    list_select_related = ['user', 'version']
    raw_id_fields = ['user', 'version']
    search_fields = ['content']
