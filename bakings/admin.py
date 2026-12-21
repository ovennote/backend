from django.contrib import admin

from .models import BakingPage, Menu, SymptomTag, Version, VersionPhoto, VersionSymptom


class SymptomTagInline(admin.TabularInline):
    model = SymptomTag
    extra = 0
    fields = ('name', 'description')


@admin.register(Menu)
class MenuAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'category', 'group', 'sort_order', 'symptom_count')
    list_filter = ('category', 'group')
    search_fields = ('name',)
    inlines = [SymptomTagInline]

    @admin.display(description='증상 수')
    def symptom_count(self, obj):
        return obj.symptoms.count()


@admin.register(SymptomTag)
class SymptomTagAdmin(admin.ModelAdmin):
    list_display = ('id', 'menu', 'name', 'description')
    list_filter = ('menu__category', 'menu')
    search_fields = ('name', 'description', 'menu__name')
    list_select_related = ('menu',)


@admin.register(BakingPage)
class BakingPageAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'user', 'menu', 'status', 'created_at')
    list_filter = ('status', 'menu')
    search_fields = ('title', 'user__nickname', 'user__email')
    list_select_related = ('user', 'menu')
    raw_id_fields = ('user',)


class VersionSymptomInline(admin.TabularInline):
    model = VersionSymptom
    extra = 0
    raw_id_fields = ('tag',)


class VersionPhotoInline(admin.TabularInline):
    model = VersionPhoto
    extra = 0
    fields = ('image', 'order', 'uploader')
    raw_id_fields = ('uploader',)


@admin.register(Version)
class VersionAdmin(admin.ModelAdmin):
    list_display = ('id', 'page', 'version_no', 'rating', 'is_public', 'created_at')
    list_filter = ('is_public', 'rating')
    search_fields = ('page__title', 'page__user__nickname', 'symptom_text')
    list_select_related = ('page',)
    raw_id_fields = ('page',)
    inlines = [VersionSymptomInline, VersionPhotoInline]


@admin.register(VersionPhoto)
class VersionPhotoAdmin(admin.ModelAdmin):
    """연결되지 않은(version 없음) 사진을 찾아 정리할 때 쓴다"""

    list_display = ('id', 'image', 'version', 'uploader', 'order', 'created_at')
    list_filter = (('version', admin.EmptyFieldListFilter),)
    raw_id_fields = ('version', 'uploader')
