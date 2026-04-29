from rest_framework.pagination import PageNumberPagination


class FlexiblePageNumberPagination(PageNumberPagination):
    """
    Default pagination for the public products listing page (infinite scroll).
    Returns 12 items per page; the frontend fetches ?page=1, ?page=2, etc.
    Accepts an optional ?page_size=N override up to 50.
    """
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 50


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
    Returns 12 items per page; the frontend can request up to 50 via ?page_size=N.
    """
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 50
