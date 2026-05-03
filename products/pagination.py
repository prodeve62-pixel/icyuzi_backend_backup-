from collections import OrderedDict
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response


class _TotalPagesMixin:
    def get_paginated_response(self, data):
        return Response(OrderedDict([
            ('count', self.page.paginator.count),
            ('total_pages', self.page.paginator.num_pages),
            ('next', self.get_next_link()),
            ('previous', self.get_previous_link()),
            ('results', data),
        ]))


class FlexiblePageNumberPagination(_TotalPagesMixin, PageNumberPagination):
    """
    Default pagination for the public products listing page (infinite scroll).
    Returns 12 items per page; the frontend fetches ?page=1, ?page=2, etc.
    Accepts an optional ?page_size=N override up to 50.
    """
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 50


class AdminPagination(_TotalPagesMixin, PageNumberPagination):
    """
    Admin/CatalogManager pagination. Defaults to 100 items; honours ?page_size=
    up to 500 for bulk exports.
    """
    page_size = 100
    page_size_query_param = 'page_size'
    max_page_size = 500


class StandardResultsSetPagination(_TotalPagesMixin, PageNumberPagination):
    """
    Shop directory pagination. Returns 12 items per page; ?page_size= up to 50.
    """
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 50


class InfiniteScrollPagination(_TotalPagesMixin, PageNumberPagination):
    """
    Infinite scroll feed pagination. Hard cap of 20 items regardless of ?page_size=
    to prevent large memory allocations from malicious callers.
    """
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 20
