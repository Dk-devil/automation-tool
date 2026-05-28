from django.contrib.auth import logout as auth_logout
from django.contrib import messages
from django.shortcuts import redirect
from django.http import JsonResponse

from .models import UserProfile


class DeactivatedUserMiddleware:
    """
    Blocks deactivated users from accessing any protected view.
    If an authenticated (non-superuser) user's UserProfile.is_active is False,
    they are logged out immediately.
      - JSON / AJAX requests  → 403 JSON response
      - HTML requests         → redirect to login with an error message
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            profile = UserProfile.objects.filter(user=request.user).first()
            if profile and not profile.is_active:
                auth_logout(request)
                msg = "Your account has been deactivated. Please contact the administrator."

                # AJAX / JSON requests
                is_ajax = (
                    request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or "application/json" in request.headers.get("Accept", "")
                )
                if is_ajax:
                    return JsonResponse({"error": msg}, status=403)

                # Normal HTML page request
                messages.error(request, msg)
                return redirect("login")

        return self.get_response(request)
