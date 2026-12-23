from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response


class ListPagination(PageNumberPagination):
    """API 명세 0장 공통 페이지네이션: `?page=1&size=20` → `{items, page, size, total}`"""

    page_size = 20
    page_size_query_param = 'size'
    max_page_size = 50

    def get_paginated_response(self, data):
        return Response({
            'items': data,
            'page': self.page.number,
            'size': self.page.paginator.per_page,
            'total': self.page.paginator.count,
        })

    def get_paginated_response_schema(self, schema):
        return {
            'type': 'object',
            'required': ['items', 'page', 'size', 'total'],
            'properties': {
                'items': schema,
                'page': {'type': 'integer', 'example': 1},
                'size': {'type': 'integer', 'example': 20},
                'total': {'type': 'integer', 'example': 132},
            },
        }


class BrowsePagination(ListPagination):
    """탐색 목록(피드·기본 레시피)용: 한 줄 3개 × 10·20·30줄(30·60·90개)을 한 번에 보도록 최대 90. 기본은 공통과 같은 20 (OVENOTE-182)"""

    max_page_size = 90
