from rest_framework import serializers

from accounts.serializers import UserSummarySerializer
from bakings.models import Menu, Version
from bakings.serializers import MenuBriefSerializer

RECIPE_BOOK_TABS = ['completed', 'bookmarks']


class RecipeBookQuerySerializer(serializers.Serializer):
    tab = serializers.ChoiceField(choices=RECIPE_BOOK_TABS, default='completed', required=False)


# ---- 응답 스키마 (뷰가 dict를 직접 만들고, 문서·검증용으로만 쓴다) ----


class RecipeChangeSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=['ovenTemp', 'bakeMinutes', 'restMinutes', 'ingredient'])
    label = serializers.CharField(help_text='온도 / 굽기 / 휴지·발효·건조 / 재료 이름')
    before = serializers.FloatField(allow_null=True)
    after = serializers.FloatField(allow_null=True)
    unit = serializers.CharField(allow_blank=True)


class RecipeHighlightSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    outcome = serializers.ChoiceField(choices=Version.Outcome.choices, help_text='결과: fail 실패 / partial 아쉬움 / success 만족')
    rating = serializers.IntegerField(allow_null=True)
    thumbnailUrl = serializers.CharField(allow_null=True)
    resultText = serializers.CharField(help_text='대표 버전의 증상·결과 설명')
    createdAt = serializers.DateTimeField()
    changes = RecipeChangeSerializer(many=True, help_text='바로 앞 버전 대비 바뀐 값 (첫 버전이면 빈 목록)')


class RecipeBookItemSerializer(serializers.Serializer):
    pageId = serializers.IntegerField()
    title = serializers.CharField()
    menu = MenuBriefSerializer()
    author = UserSummarySerializer()
    coverImageUrl = serializers.CharField(allow_blank=True)
    status = serializers.CharField()
    versionCount = serializers.IntegerField(help_text='보는 사람에게 보이는 버전 수')
    latestVersionNo = serializers.IntegerField(allow_null=True)
    overcomeBadge = serializers.BooleanField(help_text='성공한 기록(결과 만족 또는 별 5개)이 있으면 true')
    firstTryBadge = serializers.BooleanField(help_text='첫 기록부터 성공이면 true (한 번에 성공)')
    highlight = RecipeHighlightSerializer(allow_null=True, help_text='가장 최근의 성공한 기록(결과 만족 또는 별 5개), 없으면 최신 버전')
    bookmarkedAt = serializers.DateTimeField(allow_null=True, help_text='북마크 탭에서만 값이 있음')


class RecipeBookSerializer(serializers.Serializer):
    completedCount = serializers.IntegerField()
    bookmarkCount = serializers.IntegerField()
    items = RecipeBookItemSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()


class AnalysisNoteSerializer(serializers.Serializer):
    analysisId = serializers.IntegerField()
    versionId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    pageId = serializers.IntegerField()
    pageTitle = serializers.CharField()
    menu = MenuBriefSerializer()
    thumbnailUrl = serializers.CharField(allow_null=True, help_text='버전 첫 사진, 없으면 null')
    cause = serializers.CharField()
    improvements = serializers.ListField(child=serializers.CharField())
    isGuess = serializers.BooleanField()
    analysisStale = serializers.BooleanField(help_text='분석 뒤 글이 바뀌어 다시 분석할 수 있으면 true')
    createdAt = serializers.DateTimeField(help_text='분석일 (다시 분석하면 새 시각)')


class BookmarkStateSerializer(serializers.Serializer):
    isBookmarked = serializers.BooleanField()
    bookmarkCount = serializers.IntegerField()


# ---- 피드 · 하트 · 댓글 (OVENOTE-123, API 명세 10장) ----

FEED_TYPES = ['all', 'following']
FEED_SORTS = ['latest', 'popular']
# '전체 메뉴'에서 이름 하나가 여러 메뉴의 태그 id로 펼쳐지므로 넉넉히
MAX_SYMPTOM_FILTERS = 30


class FeedQuerySerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=FEED_TYPES, default='all', required=False)
    sort = serializers.ChoiceField(choices=FEED_SORTS, default='latest', required=False)
    # 대분류(OVENOTE-166): 메뉴를 고르지 않고 제과·제빵만 골라도 그 분류의 기록만
    category = serializers.ChoiceField(choices=Menu.Category.choices, required=False)
    # 중분류(OVENOTE-172): 쿠키·구움과자, 식사빵… 대분류와 같이 오면 둘 다 맞아야 한다
    group = serializers.CharField(required=False, allow_blank=True, max_length=30)
    menuId = serializers.IntegerField(min_value=1, required=False)
    symptomIds = serializers.CharField(required=False, allow_blank=True)
    q = serializers.CharField(required=False, allow_blank=True, max_length=50)

    def validate_symptomIds(self, value):
        """'3,5' → [3, 5]. 비어 있으면 필터 없음."""
        parts = [p.strip() for p in value.split(',') if p.strip()]
        try:
            ids = sorted({int(p) for p in parts})
        except ValueError:
            raise serializers.ValidationError('증상 태그 id를 쉼표로 구분해 보내 주세요.')
        if any(i < 1 for i in ids):
            raise serializers.ValidationError('증상 태그 id를 쉼표로 구분해 보내 주세요.')
        if len(ids) > MAX_SYMPTOM_FILTERS:
            raise serializers.ValidationError(f'증상은 {MAX_SYMPTOM_FILTERS}개까지 고를 수 있어요.')
        return ids

    def validate_q(self, value):
        return value.strip()


class FeedItemSerializer(serializers.Serializer):
    versionId = serializers.IntegerField()
    pageId = serializers.IntegerField()
    versionNo = serializers.IntegerField()
    pageTitle = serializers.CharField()
    menuId = serializers.IntegerField()
    menuName = serializers.CharField()
    author = UserSummarySerializer()
    thumbnailUrl = serializers.CharField(allow_null=True)
    symptoms = serializers.ListField(child=serializers.CharField(), help_text='증상 태그 이름(고른 순서)')
    resultText = serializers.CharField(help_text='이 버전의 증상·결과 설명')
    changes = RecipeChangeSerializer(many=True, help_text='같은 페이지의 바로 앞 공개 버전 대비 바뀐 값 (없으면 빈 목록)')
    outcome = serializers.ChoiceField(choices=Version.Outcome.choices, help_text='결과: fail 실패 / partial 아쉬움 / success 만족')
    rating = serializers.IntegerField(allow_null=True)
    likeCount = serializers.IntegerField()
    commentCount = serializers.IntegerField()
    isLiked = serializers.BooleanField()
    isBookmarked = serializers.BooleanField(help_text='이 버전의 페이지를 저장했는지 (북마크는 페이지 단위)')
    overcomeBadge = serializers.BooleanField(help_text='페이지의 공개 버전 중 성공한 기록(결과 만족 또는 별 5개)이 있으면 true')
    firstTryBadge = serializers.BooleanField(help_text='페이지의 첫 공개 버전부터 성공이면 true (한 번에 성공)')
    createdAt = serializers.DateTimeField()


class FeedSerializer(serializers.Serializer):
    items = FeedItemSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()


# ---- '나도 같은 실패' 검색 (OVENOTE-156, API 명세 11장) ----

MAX_SIMILAR_QUERY = 100


class SimilarFailureQuerySerializer(serializers.Serializer):
    q = serializers.CharField(max_length=MAX_SIMILAR_QUERY, error_messages={
        'required': '찾고 싶은 실패를 적어 주세요.',
        'blank': '찾고 싶은 실패를 적어 주세요.',
        'max_length': f'검색어는 {MAX_SIMILAR_QUERY}자까지 쓸 수 있어요.',
    })
    menuId = serializers.IntegerField(min_value=1, required=False)
    symptomIds = serializers.CharField(required=False, allow_blank=True)
    overcomeOnly = serializers.BooleanField(required=False, default=False)

    validate_symptomIds = FeedQuerySerializer.validate_symptomIds


class SimilarToVersionSerializer(serializers.Serializer):
    overcomeOnly = serializers.BooleanField(required=False, default=False,
                                            help_text='true면 극복 완료(별 5개) 페이지의 글만')


class SimilarFailureItemSerializer(FeedItemSerializer):
    similarity = serializers.FloatField(help_text='비슷한 정도 0~1 (1에 가까울수록 비슷)')
    solvedInVersionId = serializers.IntegerField(
        allow_null=True, help_text='그 페이지에서 극복한(별 5개) 첫 공개 버전. 아직 극복 전이면 null')


class SimilarFailureListSerializer(serializers.Serializer):
    items = SimilarFailureItemSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()
    method = serializers.ChoiceField(
        choices=['meaning', 'text'],
        help_text='meaning: 임베딩(뜻) 검색 / text: 색인이 꺼져 있거나 실패해서 글자 비교로 대신함')


class LikeStateSerializer(serializers.Serializer):
    isLiked = serializers.BooleanField()
    likeCount = serializers.IntegerField()


class CommentWriteSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=500, trim_whitespace=True, error_messages={
        'blank': '댓글 내용을 적어 주세요.',
        'max_length': '댓글은 500자까지 쓸 수 있어요.',
    })


class CommentSerializer(serializers.Serializer):
    commentId = serializers.IntegerField(source='id')
    versionId = serializers.IntegerField(source='version_id')
    author = UserSummarySerializer(source='user')
    content = serializers.CharField()
    createdAt = serializers.DateTimeField(source='created_at')
    updatedAt = serializers.DateTimeField(source='updated_at')
    isMine = serializers.SerializerMethodField()

    def get_isMine(self, obj) -> bool:
        request = self.context.get('request')
        return bool(request and request.user.is_authenticated and request.user.id == obj.user_id)


class CommentListSerializer(serializers.Serializer):
    items = CommentSerializer(many=True)
    page = serializers.IntegerField()
    size = serializers.IntegerField()
    total = serializers.IntegerField()
