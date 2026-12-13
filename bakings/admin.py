from django.contrib import admin

from .models import Menu, SymptomTag


class SymptomTagInline(admin.TabularInline):
    model = SymptomTag
    extra = 0
    fields = ('name', 'description')


@admin.register(Menu)
class MenuAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'category', 'symptom_count')
    list_filter = ('category',)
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
