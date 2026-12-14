from django.contrib import admin

from .models import Bookmark


@admin.register(Bookmark)
class BookmarkAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'page', 'created_at']
    list_select_related = ['user', 'page']
    raw_id_fields = ['user', 'page']
