"""Public production policy; isolated regression data remains intact."""

from django.conf import settings
from django.http import Http404, JsonResponse


def real_accounts(query, prefix=""):
    if not settings.REAL_SPOT_ONLY:
        return query
    return query.filter(**{f"{prefix}environment": "live"}).exclude(
        **{f"{prefix}exchange__adapter_code": "simulator"}
    )


def spot_markets(query, prefix=""):
    if not settings.REAL_SPOT_ONLY:
        return query
    return query.filter(**{f"{prefix}market_type": "spot"})


class RealSpotPublicMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.real_spot_only = settings.REAL_SPOT_ONLY
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not request.real_spot_only:
            return None
        name = request.resolver_match.url_name or ""
        if name.startswith("api-paper"):
            return JsonResponse({"error": "route_unavailable"}, status=404)
        if name.startswith("paper-") or name == "operations-resolve-dead-letter":
            raise Http404
        if name == "api-market-chart" and request.GET.get("trade"):
            return JsonResponse({"error": "route_unavailable"}, status=404)
        return None
