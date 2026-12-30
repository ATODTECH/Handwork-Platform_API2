from django.contrib import admin

from referrals.models import Marketer, Referral, ReferralCode, ReferralReward, SignupCode


@admin.register(ReferralCode)
class ReferralCodeAdmin(admin.ModelAdmin):
    list_display = ("code", "user", "created_at")
    search_fields = ("code", "user__email")


@admin.register(Marketer)
class MarketerAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "phone", "state", "is_active", "created_at")
    list_filter = ("is_active", "state")
    search_fields = ("name", "code", "phone")
    readonly_fields = ("code",)


@admin.register(SignupCode)
class SignupCodeAdmin(admin.ModelAdmin):
    list_display = ("user", "code", "marketer", "friend", "created_at")
    search_fields = ("user__email", "code", "marketer__name")
    raw_id_fields = ("user", "friend")


@admin.register(Referral)
class ReferralAdmin(admin.ModelAdmin):
    list_display = ("referrer", "referred", "role", "status", "created_at", "qualified_at")
    list_filter = ("role", "status")
    search_fields = ("referrer__email", "referred__email")


@admin.register(ReferralReward)
class ReferralRewardAdmin(admin.ModelAdmin):
    list_display = ("owner", "kind", "percent", "status", "booking", "created_at", "used_at")
    list_filter = ("kind", "status")
    search_fields = ("owner__email",)
