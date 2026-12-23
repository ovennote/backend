from django.db.models import Case, IntegerField, Q, Value, When
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import ErrorSerializer
from ai.services.recipe_recommend import recommend_recipes
from accounts.views import PublicAPIView
from config.pagination import BrowsePagination, ListPagination

from .models import Recipe
from .serializers import (
    RecipeDetailSerializer, RecipeQuerySerializer, RecipeSummarySerializer, RecommendedListSerializer,
    RecommendedQuerySerializer, RecommendedRecipeSerializer,
)

RECIPE_NOT_FOUND = {'code': 'RECIPE_NOT_FOUND', 'message': '레시피를 찾을 수 없어요.'}

# 팀이 직접 넣은 한국 레시피 → YouTube(한국 채널) → TheMealDB(번역) 순으로 먼저 보여 준다
SOURCE_ORDER = Case(
    When(source_type=Recipe.SourceType.SEED, then=Value(0)),
    When(source_type=Recipe.SourceType.YOUTUBE, then=Value(1)),
    default=Value(2),
    output_field=IntegerField(),
)


def recipe_queryset(menu_id=None, q=''):
    recipes = Recipe.objects.select_related('menu')
    if menu_id is not None:
        recipes = recipes.filter(menu_id=menu_id)
    if q:
        recipes = recipes.filter(
            Q(title__icontains=q) | Q(menu__name__icontains=q) | Q(source_name__icontains=q)
        )
    return recipes.annotate(source_order=SOURCE_ORDER).order_by('source_order', 'id')


class RecipeListView(PublicAPIView):
    """GET /api/v1/recipes/?menuId&q&page&size — 기본 레시피 탐색 (페이지를 시작할 레시피 고르기)"""

    @extend_schema(
        parameters=[
            OpenApiParameter('menuId', int, required=False, description='이 메뉴의 레시피만'),
            OpenApiParameter('q', str, required=False, description='레시피 제목·메뉴 이름·출처(채널명) 검색 (50자)'),
            OpenApiParameter('page', int, required=False),
            OpenApiParameter('size', int, required=False, description='기본 20, 최대 90 (탐색 화면은 30·60·90)'),
        ],
        responses={200: RecipeSummarySerializer(many=True), 400: None},
        tags=['recipes'],
    )
    def get(self, request):
        query = RecipeQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        paginator = BrowsePagination()
        recipes = paginator.paginate_queryset(
            recipe_queryset(data.get('menuId'), data.get('q', '')), request, view=self,
        )
        return paginator.get_paginated_response(RecipeSummarySerializer(recipes, many=True).data)


class RecommendedRecipesView(APIView):
    """GET /api/v1/recipes/recommended/?size — 내 실패와 실력에 맞춘 레시피 추천 (OVENOTE-110)

    고르는 규칙은 ai.services.recipe_recommend(OVENOTE-114)에 있다. AI(GMS)는 부르지 않는다.
    기록이 없는 새 사용자는 서로 다른 메뉴의 쉬운 레시피가 나온다. 취향 설문에 답했으면 경험에 맞는 난이도와
    관심 분야 레시피가 먼저 나온다. 이미 시작해 본 레시피는 빠진다.
    """

    @extend_schema(
        parameters=[OpenApiParameter('size', int, required=False, description='기본 4, 최대 8')],
        responses={200: RecommendedListSerializer, 400: None, 401: ErrorSerializer},
        tags=['recipes'],
    )
    def get(self, request):
        query = RecommendedQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        picked = recommend_recipes(request.user, k=query.validated_data['size'])
        recipes = Recipe.objects.select_related('menu').in_bulk([item['recipeId'] for item in picked])
        ordered = [recipes[item['recipeId']] for item in picked]  # 점수 높은 순 그대로
        reasons = {item['recipeId']: item['reason'] for item in picked}
        data = RecommendedRecipeSerializer(ordered, many=True, context={'reasons': reasons}).data
        return Response({'items': data})


class RecipeDetailView(PublicAPIView):
    """GET /api/v1/recipes/{recipeId}/ — 기본 레시피 상세 (재료·과정·굽기·출처)"""

    @extend_schema(responses={200: RecipeDetailSerializer, 404: ErrorSerializer}, tags=['recipes'])
    def get(self, request, recipe_id):
        recipe = Recipe.objects.select_related('menu').filter(pk=recipe_id).first()
        if recipe is None:
            return Response(RECIPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(RecipeDetailSerializer(recipe).data)
