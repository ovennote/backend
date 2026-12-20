from django.contrib import admin

from .models import AIAnalysis, AIComparison, ChatMessage, ChatSession, LlmUsage


@admin.register(AIAnalysis)
class AIAnalysisAdmin(admin.ModelAdmin):
    list_display = ['id', 'version', 'model', 'prompt_version', 'is_guess', 'input_tokens', 'output_tokens',
                    'created_at']
    list_filter = ['model', 'is_guess']
    raw_id_fields = ['version']


@admin.register(AIComparison)
class AIComparisonAdmin(admin.ModelAdmin):
    list_display = ['id', 'page', 'covered_version_count', 'is_public', 'model', 'updated_at']
    list_filter = ['is_public', 'model']
    raw_id_fields = ['page']


@admin.register(LlmUsage)
class LlmUsageAdmin(admin.ModelAdmin):
    list_display = ['feature', 'model', 'input_tokens', 'output_tokens', 'credits', 'user', 'created_at']
    list_filter = ['feature', 'model']


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    fields = ['role', 'content', 'created_at']
    readonly_fields = ['created_at']


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'title', 'version', 'last_message_at']
    raw_id_fields = ['user', 'version']
    inlines = [ChatMessageInline]
