from rest_framework.pagination import PageNumberPagination


class FlexiblePageNumberPagination(PageNumberPagination):
    """
    Drop-in replacement for the global PageNumberPagination.
    Allows the frontend to request up to 100 items per page via ?page_size=N.
    Falls back to the global PAGE_SIZE (24) when the param is absent.
    """
    page_size_query_param = 'page_size'
    max_page_size = 100
