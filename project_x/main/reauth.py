"""Asking for the password again before money can move"""
from rest_framework import status
from rest_framework.response import Response

from main.sides import usable_sides


def password_problem(request):
    """
    Someone with both sides opens their wallet with the same login they hire people with, so withdrawing and
    changing bank details need `password` in the request. Returns the response to send when it's missing or
    wrong, else None. Accounts with one side (and the mobile app) are unaffected.
    """
    from main.views.user_auth import _client_ip, clear_login_failures, login_locked, record_login_failure

    user = request.user
    if len(usable_sides(user)) < 2:
        return None
    password = request.data.get("password")
    if not password:
        return Response({"password": ["Enter your password to continue."]}, status=status.HTTP_400_BAD_REQUEST)
    # Wrong guesses count towards the sign-in limit
    ip = _client_ip(request)
    if login_locked(user.email, ip):
        return Response({"password": ["Too many wrong passwords. Wait a few minutes and try again."]},
                        status=status.HTTP_429_TOO_MANY_REQUESTS)
    if not user.check_password(password):
        record_login_failure(user.email, ip)
        return Response({"password": ["That password isn't right."]}, status=status.HTTP_400_BAD_REQUEST)
    clear_login_failures(user.email, ip)
    return None
