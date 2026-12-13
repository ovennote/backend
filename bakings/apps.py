from django.apps import AppConfig


class BakingsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'bakings'

    def ready(self):
        from . import signals  # noqa: F401
