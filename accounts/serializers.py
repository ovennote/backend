from rest_framework import serializers


class TokenRefreshRequestSerializer(serializers.Serializer):
    refreshToken = serializers.CharField()


class TokenRefreshResponseSerializer(serializers.Serializer):
    accessToken = serializers.CharField()
