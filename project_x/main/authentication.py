from rest_framework_simplejwt.authentication import JWTAuthentication


class SideJWTAuthentication(JWTAuthentication):
    """Signs the person in and remembers which side the token was issued for (see main/sides.py)"""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        user._token_side = validated_token.get("side")
        return user
