from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import BakingProfile, Follow, OvenProfile, User


class OvenProfileInline(admin.StackedInline):
    model = OvenProfile
    can_delete = False
    extra = 0


class BakingProfileInline(admin.StackedInline):
    model = BakingProfile
    can_delete = False
    extra = 0


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = [OvenProfileInline, BakingProfileInline]
    ordering = ('-date_joined',)
    list_display = ('email', 'nickname', 'is_staff', 'is_active', 'date_joined')
    search_fields = ('email', 'nickname')
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('프로필', {'fields': ('nickname', 'profile_image', 'bio', 'region_nx', 'region_ny')}),
        ('권한', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('기록', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'nickname', 'password1', 'password2'),
        }),
    )


@admin.register(Follow)
class FollowAdmin(admin.ModelAdmin):
    list_display = ['id', 'follower', 'following', 'created_at']
    list_select_related = ['follower', 'following']
    raw_id_fields = ['follower', 'following']
