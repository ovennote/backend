from django.contrib import admin

from .models import AIAnalysis


@admin.register(AIAnalysis)
class AIAnalysisAdmin(admin.ModelAdmin):
    list_display = ['id', 'version', 'model', 'prompt_version', 'is_guess', 'input_tokens', 'output_tokens',
                    'created_at']
    list_filter = ['model', 'is_guess']
    raw_id_fields = ['version']
