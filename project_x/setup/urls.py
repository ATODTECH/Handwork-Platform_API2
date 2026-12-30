from django.urls import path, include
from django.http import JsonResponse
from django.contrib import admin
from django.urls import path, include
from rest_framework import routers
from main.views.user_auth import (
    SignUpUserView, SignInUserView, SignUpArtisanViewSet,
    SkillViewSet, BankDetailViewSet, ResetPassword, RatingViewSet, delete_account,
    get_my_ratings, NotificationViewSet,
    ForgotPasswordRequestOTP, ForgotPasswordVerifyOTP
)
from main.views.admin_artisans import AdminArtisanViewSet
from main.views.admin_users import AdminUserViewSet
from main.views.admin_staff import AdminStaffViewSet, MyStaffProfileViewSet
from support.views import AdminSupportViewSet, TicketViewSet
from referrals.marketers import AdminMarketerViewSet
from referrals.views import my_referrals
from main.views.tours import tours
from main.views.account_sides import account_sides, switch_side
from main.views.reports import AdminReportViewSet, ReportViewSet
from services.views.admin_services import AdminServiceViewSet
from services.views.payouts import AdminWithdrawalViewSet, WithdrawalViewSet, wallet
from services.views.admin_overview import admin_overview
from services.views.admin_analytics import admin_analytics
from services.views.admin_notifications import admin_notifications
from services.views.admin_bookings import AdminBookingViewSet
from services.views.advances import AdminAdvanceViewSet, AdvanceRequestViewSet
from services.views.admin_marketplace import AdminOfferViewSet, AdminRequestViewSet
from services.views.marketplace import JobRequestViewSet, OfferViewSet
from services.views.service import ServiceViewSet, ServiceSearchViewSet, CategoryViewSet, GetServices
from services.views.job_process import ArtisanPaymentsView, BookArtisanViewSet, get_my_bookings, MyFilteredBookings, toggle_availability, get_today_bookings, pay_booking, verify_booking_payment, confirm_booking, cancel_booking, report_problem, pay_deposit, pay_balance, paystack_webhook, MaterialQuoteViewSet, ArtisanEarningsView, ArtisanEarningsFilterView
from rest_framework_simplejwt.views import TokenBlacklistView, TokenRefreshView

def health_check(request):
    return JsonResponse({"status": "ok", "service": "User Artisan API", "version": "1.0"})

router = routers.DefaultRouter(trailing_slash=False)

router.register("user", SignUpUserView, basename='signup-user')
router.register("artisan", SignUpArtisanViewSet, basename='signup-artisan')
router.register("skill", SkillViewSet, basename='artisan-skill')
router.register("services", ServiceViewSet, basename="service")
router.register("category", CategoryViewSet, basename='categories')
router.register("bank_details", BankDetailViewSet, basename='artisan_bank')
router.register("service", ServiceSearchViewSet, basename='service-search')
router.register("artisan_rating", RatingViewSet, basename='rating_viewset')
router.register("book/artisan", BookArtisanViewSet, basename='book-artisan')
router.register("my_bookings/filter", MyFilteredBookings, basename='filtered-bookings')
router.register("notifications", NotificationViewSet, basename='notifications')
router.register("material_quotes", MaterialQuoteViewSet, basename='material-quote')
router.register("admin/artisans", AdminArtisanViewSet, basename="admin-artisans")
router.register("admin/users", AdminUserViewSet, basename="admin-users")
router.register("admin/staff", AdminStaffViewSet, basename="admin-staff")
router.register("admin/marketers", AdminMarketerViewSet, basename="admin-marketers")
router.register("support/tickets", TicketViewSet, basename="support-tickets")
router.register("admin/support", AdminSupportViewSet, basename="admin-support")
router.register("admin/services", AdminServiceViewSet, basename="admin-services")
router.register("withdrawals", WithdrawalViewSet, basename="withdrawals")
router.register("admin/withdrawals", AdminWithdrawalViewSet, basename="admin-withdrawals")
router.register("admin/bookings", AdminBookingViewSet, basename="admin-bookings")
router.register("advances", AdvanceRequestViewSet, basename="advances")
router.register("admin/advances", AdminAdvanceViewSet, basename="admin-advances")
router.register("admin/requests", AdminRequestViewSet, basename="admin-requests")
router.register("admin/offers", AdminOfferViewSet, basename="admin-offers")
router.register("requests", JobRequestViewSet, basename="job-requests")
router.register("offers", OfferViewSet, basename="offers")
router.register("reports", ReportViewSet, basename="reports")
router.register("admin/reports", AdminReportViewSet, basename="admin-reports")

urlpatterns = [
    path('', health_check, name='health-check'),
    path('admin/', admin.site.urls),
    path('', include('chat.urls')),
    path("api/reset/password", ResetPassword.as_view(), name='reset-password'),
    path('signin/client', SignInUserView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    # Sign-out: revokes the refresh token so it can't be used again
    path('api/token/blacklist/', TokenBlacklistView.as_view(), name='token_blacklist'),
    path('api/get_services', GetServices.as_view(), name='get_services'),
    path('api/my_rating/<str:pk>', get_my_ratings, name='ratings'),
    path('api/my_bookings', get_my_bookings, name='user-bookings'),
    path('api/toggle_availability', toggle_availability, name="toggle-switch"),
    path('api/bookings', get_today_bookings, name="today-bookings"),
    path('api/wallet', wallet, name='wallet'),
    path('api/admin/overview', admin_overview, name='admin-overview'),
    path('api/referrals/me', my_referrals, name='my-referrals'),
    path('api/tours', tours, name='tours'),
    path('api/account/sides', account_sides, name='account-sides'),
    path('api/account/switch', switch_side, name='account-switch'),
    path('api/admin/me', MyStaffProfileViewSet.as_view({'get': 'list', 'patch': 'partial_update'}), name='admin-me'),
    path('api/admin/me/password', MyStaffProfileViewSet.as_view({'post': 'password'}), name='admin-me-password'),
    path('api/admin/analytics', admin_analytics, name='admin-analytics'),
    path('api/admin/notifications', admin_notifications, name='admin-notifications'),
    path('api/book/<int:pk>/pay', pay_booking, name='pay-booking'),
    path('api/book/<int:pk>/verify-payment', verify_booking_payment, name='verify-booking-payment'),
    path('api/book/<int:pk>/confirm', confirm_booking, name='confirm-booking'),
    path('api/book/<int:pk>/cancel', cancel_booking, name='cancel-booking'),
    path('api/book/<int:pk>/report', report_problem, name='report-problem'),
    path('api/book/<int:pk>/pay-deposit/', pay_deposit, name='pay-deposit'),
    path('api/book/<int:pk>/pay-balance/', pay_balance, name='pay-balance'),
    path('api/paystack/webhook/', paystack_webhook, name='paystack-webhook'),
    path('api/artisan/earnings/', ArtisanEarningsView.as_view(), name='artisan-earnings'),
    path('api/artisan/earnings/filter/', ArtisanEarningsFilterView.as_view(), name='artisan-earnings-filter'),
    path('api/artisan/payments/', ArtisanPaymentsView.as_view(), name='artisan-payments'),
    path("api/forgot-password/request-otp", ForgotPasswordRequestOTP.as_view(), name='forgot-password-request-otp'),
    path("api/forgot-password/verify-otp", ForgotPasswordVerifyOTP.as_view(), name='forgot-password-verify-otp'),
    path('api/delete-account', delete_account, name='delete_account'),

    path('v2/contact/', include('contact.urls')),

    path("api/", include(router.urls)),
]