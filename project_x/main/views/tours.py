from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

# The dashboard walkthroughs the frontend knows about
TOURS = {"customer", "artisan"}

# The admin console's walkthroughs (the web's `lib/admin-tours.ts`): the whole console, then one per page.
# Only staff can mark these seen.
ADMIN_TOURS = {
    "admin",
    "admin-dashboard",
    "admin-artisans",
    "admin-payouts",
    "admin-advances",
    "admin-users",
    "admin-requests",
    "admin-bookings",
    "admin-services",
    "admin-reported-content",
    "admin-reports",
    "admin-support",
    "admin-notifications",
    "admin-settings",
}


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def tours(request):
    """GET: the walkthroughs this account has seen. POST {"tour": "customer"}: mark one seen, so it doesn't start again."""
    user = request.user
    if request.method == "POST":
        tour = request.data.get("tour")
        allowed = TOURS | ADMIN_TOURS if user.is_staff else TOURS
        if tour not in allowed:
            return Response({"tour": [f"Choose one of: {', '.join(sorted(allowed))}."]}, status=status.HTTP_400_BAD_REQUEST)
        if tour not in user.seen_tours:
            user.seen_tours = [*user.seen_tours, tour]
            user.save(update_fields=["seen_tours"])
    return Response({"seen": user.seen_tours})
