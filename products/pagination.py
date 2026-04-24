from rest_framework.pagination import PageNumberPagination


class FlexiblePageNumberPagination(PageNumberPagination):
    """
    Drop-in replacement for the global PageNumberPagination.
    Allows the frontend to request up to 100 items per page via ?page_size=N.
    Falls back to the global PAGE_SIZE (24) when the param is absent.
    """
    page_size_query_param = 'page_size'
    max_page_size = 100


class AdminPagination(PageNumberPagination):
    """
    Pagination for admin/privileged users.
    Defaults to 100 items per page without the frontend needing to pass ?page_size=.
    Still honours an explicit ?page_size= up to 500 for power-user exports.
    """
    page_size = 100
    page_size_query_param = 'page_size'
    max_page_size = 500


class StandardResultsSetPagination(PageNumberPagination):
    """
    Standard pagination for public list endpoints such as the shop directory.
    Returns 50 items per page; the frontend can request up to 200 via ?page_size=N.
    """
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200
