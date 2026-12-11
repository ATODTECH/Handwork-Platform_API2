from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

# The dashboard walkthroughs the frontend knows about
TOURS = {"customer", "artisan"}


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def tours(request):
    """GET: the walkthroughs this account has seen. POST {"tour": "customer"}: mark one seen, so it doesn't start again."""
    user = request.user
    if request.method == "POST":
        tour = request.data.get("tour")
        if tour not in TOURS:
            return Response({"tour": [f"Choose one of: {', '.join(sorted(TOURS))}."]}, status=status.HTTP_400_BAD_REQUEST)
        if tour not in user.seen_tours:
            user.seen_tours = [*user.seen_tours, tour]
            user.save(update_fields=["seen_tours"])
    return Response({"seen": user.seen_tours})
