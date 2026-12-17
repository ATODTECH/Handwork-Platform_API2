"""
Staff moderating the request-and-offer marketplace: every request with its offers, closing a request that
breaks the rules, and withdrawing an offer. Once a request has a booking, the Bookings page takes over.
"""
import logging

from django.db import transaction
from django.db.models import Count, Max, Prefetch, Q
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from main.models import Notification
from services.models.marketplace_models import JobRequest, Offer
from services.models.services_models import Services
from services.serializers.admin_marketplace_serializers import (
    AdminOfferSerializer, AdminRequestDetailSerializer, AdminRequestSerializer, AssignServiceSerializer,
    StaffActionSerializer,
)
from services.views.marketplace import matching_providers, with_offer_counts

logger = logging.getLogger("services")

REMOVED = "Removed by our team."

REQUEST_FILTERS = {
    "open": Q(status="OPEN"),
    "booked": Q(status="ACCEPTED"),
    "closed": Q(status="CLOSED"),
    "draft": Q(status="DRAFT"),
    # For a service we don't list yet, still to be moved onto a real one
    "unlisted": ~Q(custom_service="") & Q(status__in=("DRAFT", "OPEN")),
}


def notify(user, message, side):
    Notification.objects.create(recipient=user, message=message, side=side, notification_type="BOOKING")


def staff_close_request(job_request, reason):
    """
    Close a draft or open request for breaking the rules, and turn down its waiting offers, telling those
    providers. The caller holds a row lock and tells the customer. Returns an error when it can't be closed.
    """
    if job_request.status == "ACCEPTED":
        return "This request has a booking. Settle it from the Bookings page."
    if job_request.status not in ("DRAFT", "OPEN"):
        return "This request is already closed."
    job_request.status = "CLOSED"
    job_request.closed_at = timezone.now()
    job_request.close_reason = f"{REMOVED} {reason}"
    job_request.save()
    for offer in job_request.offers.filter(status="SUBMITTED").select_related("provider"):
        offer.status = "REJECTED"
        offer.rejection_note = "The request was removed."
        offer.save(update_fields=["status", "rejection_note", "updated_at"])
        notify(offer.provider, f"\"{job_request.title}\" was removed, so your offer is closed.", side="ARTISAN")
    return None


def staff_withdraw_offer(offer):
    """Withdraw a waiting offer for breaking the rules. The caller holds a row lock and tells the people involved."""
    if offer.status == "ACCEPTED":
        return "This offer was accepted and has a booking. Settle it from the Bookings page."
    if offer.status != "SUBMITTED":
        return "This offer is no longer waiting for an answer."
    offer.status = "WITHDRAWN"
    offer.rejection_note = REMOVED
    offer.save(update_fields=["status", "rejection_note", "updated_at"])
    return None


class AdminRequestViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Every request (?status=open|booked|closed|draft|unlisted, ?search=), `counts`, `close`, the unlisted
    services customers asked for (`unlisted`), and `assign_service` to move such requests onto a real one
    """
    permission_classes = [IsAdminUser]

    def get_serializer_class(self):
        return (AdminRequestDetailSerializer if self.action in ("retrieve", "close", "assign_service")
                else AdminRequestSerializer)

    def get_queryset(self):
        queryset = with_offer_counts(
            JobRequest.objects.select_related("customer", "target_provider", "category", "booking")
            .prefetch_related("services")
        )
        if self.action in ("retrieve", "close", "assign_service"):
            queryset = queryset.prefetch_related(
                "attachments",
                Prefetch("offers", queryset=Offer.objects.select_related("provider").prefetch_related("revisions")),
            )
        status_filter = REQUEST_FILTERS.get(self.request.query_params.get("status", ""))
        if status_filter is not None:
            queryset = queryset.filter(status_filter)
        search = self.request.query_params.get("search", "").strip()
        if search:
            matches = (Q(title__icontains=search) | Q(custom_service__icontains=search)
                       | Q(customer__first_name__icontains=search)
                       | Q(customer__last_name__icontains=search) | Q(customer__email__icontains=search))
            digits = search.upper().removeprefix("REQ-").lstrip("0")
            if digits.isdigit():
                matches |= Q(pk=int(digits))
            queryset = queryset.filter(matches)
        return queryset.order_by("-created_at")

    @action(detail=False, methods=["get"])
    def counts(self, request):
        return Response(JobRequest.objects.aggregate(
            all=Count("pk"), **{name: Count("pk", filter=condition) for name, condition in REQUEST_FILTERS.items()}
        ))

    @action(detail=False, methods=["get"])
    def unlisted(self, request):
        """What customers typed for services we don't list, most asked for first: the services to add next"""
        rows = (JobRequest.objects.filter(REQUEST_FILTERS["unlisted"])
                .annotate(key=Lower("custom_service"))
                .values("key", "category_id", "category__name")
                .annotate(count=Count("pk"), name=Max("custom_service"), latest=Max("created_at"))
                .order_by("-count", "-latest"))
        return Response([{
            "name": row["name"], "category_id": row["category_id"], "category": row["category__name"],
            "count": row["count"], "latest": row["latest"],
        } for row in rows])

    @action(detail=True, methods=["post"], url_path="assign-service")
    def assign_service(self, request, pk=None):
        serializer = AssignServiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            job_request = get_object_or_404(JobRequest.objects.select_for_update(of=("self",)), pk=pk)
            if not job_request.custom_service:
                return Response({"detail": "This request is already for a service we list."},
                                status=status.HTTP_400_BAD_REQUEST)
            if job_request.status not in ("DRAFT", "OPEN"):
                return Response({"detail": "Only a draft or open request can be moved."},
                                status=status.HTTP_400_BAD_REQUEST)
            typed = job_request.custom_service
            service = data.get("service")
            if service is None:
                service = Services.objects.create(name=data["new_service"], description=data.get("description") or typed)
            category = data.get("category") or job_request.category
            if category is not None:
                category.service.add(service)

            requests = JobRequest.objects.select_for_update(of=("self",)).filter(pk=job_request.pk)
            if data["same_name"]:
                requests = JobRequest.objects.select_for_update(of=("self",)).filter(
                    REQUEST_FILTERS["unlisted"], custom_service__iexact=typed)
            moved = list(requests.select_related("customer"))
            for item in moved:
                item.services.add(service)
                item.custom_service = ""
                if item.category_id is None and category is not None:
                    item.category = category
                item.save(update_fields=["custom_service", "category", "updated_at"])

        for item in moved:
            if item.status == "OPEN":
                notify(item.customer, f"We've listed \"{service.name}\" as a service, so providers who offer it can "
                                      f"now find your request \"{item.title}\".", side="USER")
                for provider in matching_providers(item):
                    if not item.offers.filter(provider=provider).exists():
                        notify(provider, f"New request near you: \"{item.title}\". Send an offer if you can do it.", side="ARTISAN")
        logger.info(f"{len(moved)} request(s) for \"{typed}\" moved to service {service.id} by {request.user.email}")
        return Response({"moved": len(moved), "service": {"id": service.id, "name": service.name},
                         "request": self.get_serializer(self.get_queryset().get(pk=job_request.pk)).data})

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        serializer = StaffActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        with transaction.atomic():
            job_request = get_object_or_404(JobRequest.objects.select_for_update(of=("self",)), pk=pk)
            problem = staff_close_request(job_request, reason)
            if problem:
                return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
        notify(job_request.customer, f"Our team removed your request \"{job_request.title}\": {reason}", side="USER")
        logger.info(f"Request {job_request.id} closed by staff {request.user.email}: {reason}")
        return Response(self.get_serializer(self.get_queryset().get(pk=job_request.pk)).data)


class AdminOfferViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """One offer, and `withdraw` to remove it"""
    permission_classes = [IsAdminUser]
    serializer_class = AdminOfferSerializer
    queryset = Offer.objects.select_related("provider", "request", "request__customer").prefetch_related("revisions")

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        serializer = StaffActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        with transaction.atomic():
            offer = get_object_or_404(Offer.objects.select_for_update(of=("self",)), pk=pk)
            problem = staff_withdraw_offer(offer)
            if problem:
                return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
        offer = self.get_queryset().get(pk=offer.pk)
        notify(offer.provider, f"Our team removed your offer on \"{offer.request.title}\": {reason}", side="ARTISAN")
        notify(offer.request.customer, f"An offer on \"{offer.request.title}\" was removed by our team.", side="USER")
        logger.info(f"Offer {offer.id} withdrawn by staff {request.user.email}: {reason}")
        return Response(self.get_serializer(offer).data)
