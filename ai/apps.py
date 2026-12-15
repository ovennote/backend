from django.apps import AppConfig


class AiConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ai'

    def ready(self):
        from . import signals  # noqa: F401  버전 저장 → '나도 같은 실패' 색인
