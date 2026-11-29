from django.contrib import admin

from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct


class CompetitorDocumentInline(admin.TabularInline):
    model = CompetitorDocument
    extra = 0
    readonly_fields = ('uploaded_at',)


@admin.register(CompetitorBrand)
class CompetitorBrandAdmin(admin.ModelAdmin):
    list_display = ['name', 'segment', 'positioning']
    list_filter = ['segment', 'positioning']
    search_fields = ['name']
    prepopulated_fields = {'slug': ('name',)}


@admin.register(CompetitorProduct)
class CompetitorProductAdmin(admin.ModelAdmin):
    list_display = ['name', 'brand', 'tier2_type', 'tier1_positioning',
                    'geller_match', 'confidence', 'status']
    list_filter = ['status', 'tier2_type', 'tier1_positioning', 'confidence', 'brand']
    search_fields = ['name', 'base_name', 'brand__name', 'geller_match_text']
    autocomplete_fields = ['geller_match', 'geller_step_up']
    readonly_fields = ['updated_at', 'source_row']
    inlines = [CompetitorDocumentInline]


@admin.register(CompetitorDocument)
class CompetitorDocumentAdmin(admin.ModelAdmin):
    list_display = ['file_name', 'product', 'kind', 'version', 'issued_on', 'is_latest']
    list_filter = ['kind', 'is_latest']
    search_fields = ['file_name', 'product__name', 'product__brand__name']
    readonly_fields = ['uploaded_at']
