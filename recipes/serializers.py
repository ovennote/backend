from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from bakings.serializers import IngredientSerializer

from .models import Recipe
from .tagging import tag_recipe


class RecipeQuerySerializer(serializers.Serializer):
    menuId = serializers.IntegerField(min_value=1, required=False)
    q = serializers.CharField(required=False, allow_blank=True, max_length=50)

    def validate_q(self, value):
        return value.strip()


class RecipeBakeSerializer(serializers.Serializer):
    """버전의 bake와 같은 모양. 수집 레시피는 값이 빠져 있을 수 있어 모두 null 가능"""

    ovenTemp = serializers.IntegerField(allow_null=True)
    bakeMinutes = serializers.IntegerField(allow_null=True)
    restMinutes = serializers.IntegerField(allow_null=True)
    restType = serializers.CharField(allow_null=True)


class RecipeSummarySerializer(serializers.ModelSerializer):
    """GET /recipes/ 목록 항목"""

    recipeId = serializers.IntegerField(source='id')
    menuId = serializers.IntegerField(source='menu_id', allow_null=True)
    menuName = serializers.CharField(source='menu.name', allow_null=True, default=None)
    ovenTemp = serializers.IntegerField(source='oven_temp', allow_null=True)
    bakeMinutes = serializers.IntegerField(source='bake_minutes', allow_null=True)
    ingredientCount = serializers.SerializerMethodField()
    stepCount = serializers.SerializerMethodField()
    sourceType = serializers.ChoiceField(source='source_type', choices=Recipe.SourceType.choices)
    sourceName = serializers.CharField(source='source_name')
    imageUrl = serializers.CharField(source='image_url')

    class Meta:
        model = Recipe
        fields = [
            'recipeId', 'menuId', 'menuName', 'title', 'servings', 'ovenTemp', 'bakeMinutes',
            'ingredientCount', 'stepCount', 'sourceType', 'sourceName', 'imageUrl', 'verified',
        ]

    def get_ingredientCount(self, obj) -> int:
        return len(obj.ingredients or [])

    def get_stepCount(self, obj) -> int:
        return len(obj.steps or [])


class RecipeDetailSerializer(RecipeSummarySerializer):
    """GET /recipes/{id}/ — 재료·과정·굽기를 버전 작성 폼에 그대로 옮길 수 있는 모양"""

    ingredients = IngredientSerializer(many=True)
    steps = serializers.ListField(child=serializers.CharField())
    bake = serializers.SerializerMethodField()
    sourceUrl = serializers.CharField(source='source_url')

    class Meta(RecipeSummarySerializer.Meta):
        fields = RecipeSummarySerializer.Meta.fields + ['ingredients', 'steps', 'bake', 'sourceUrl']

    @extend_schema_field(RecipeBakeSerializer(allow_null=True))
    def get_bake(self, obj):
        if obj.oven_temp is None and obj.bake_minutes is None:
            return None
        return {
            'ovenTemp': obj.oven_temp, 'bakeMinutes': obj.bake_minutes,
            'restMinutes': obj.rest_minutes, 'restType': obj.rest_type or None,
        }


class RecommendedQuerySerializer(serializers.Serializer):
    size = serializers.IntegerField(min_value=1, max_value=8, required=False, default=4)


class RecommendedRecipeSerializer(RecipeSummarySerializer):
    """GET /recipes/recommended/ 항목 — 목록 항목 + 난이도 + 추천 이유 (OVENOTE-110)"""

    difficulty = serializers.SerializerMethodField()
    reason = serializers.SerializerMethodField()

    class Meta(RecipeSummarySerializer.Meta):
        fields = RecipeSummarySerializer.Meta.fields + ['difficulty', 'reason']

    @extend_schema_field(serializers.ChoiceField(choices=Recipe.Difficulty.choices))
    def get_difficulty(self, obj):
        # tag_recipes를 아직 안 돌린 DB에서도 추천 서비스와 같은 값을 보여 준다
        return obj.difficulty or tag_recipe(obj)[0]

    def get_reason(self, obj) -> str:
        return self.context['reasons'][obj.id]


class RecommendedListSerializer(serializers.Serializer):
    items = RecommendedRecipeSerializer(many=True)
