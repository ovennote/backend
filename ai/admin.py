from django.contrib import admin

from .models import AIAnalysis, LlmUsage


@admin.register(AIAnalysis)
class AIAnalysisAdmin(admin.ModelAdmin):
    list_display = ['id', 'version', 'model', 'prompt_version', 'is_guess', 'input_tokens', 'output_tokens',
                    'created_at']
    list_filter = ['model', 'is_guess']
    raw_id_fields = ['version']


@admin.register(LlmUsage)
class LlmUsageAdmin(admin.ModelAdmin):
    list_display = ['feature', 'model', 'input_tokens', 'output_tokens', 'credits', 'user', 'created_at']
    list_filter = ['feature', 'model']
