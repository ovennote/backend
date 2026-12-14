from django.contrib import admin

from .models import Recipe


@admin.register(Recipe)
class RecipeAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'menu', 'source_type', 'source_name', 'verified')
    list_filter = ('source_type', 'verified', 'menu')
    search_fields = ('title', 'source_name')
