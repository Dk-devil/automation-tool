import re
from django.contrib.auth.models import User
from rest_framework import serializers


class SignUpSerializer(serializers.Serializer):
    username = serializers.CharField()
    email = serializers.EmailField()
    password1 = serializers.CharField()
    password2 = serializers.CharField()

    def validate_username(self, value):
        value = value.strip()

        # Only alphanumeric
        if not re.fullmatch(r"[a-zA-Z0-9]+", value):
            raise serializers.ValidationError(
                "Username must be alphanumeric only. No special characters allowed."
            )

        # Restrict fully numeric usernames
        if value.isdigit():
            raise serializers.ValidationError(
                "Username cannot contain only numbers."
            )

        # Minimum length
        if len(value) < 5:
            raise serializers.ValidationError(
                "Username must be at least 5 characters long."
            )

        # Maximum length
        if len(value) > 20:
            raise serializers.ValidationError(
                "Username cannot exceed 20 characters."
            )

        # Existing username check
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError(
                "This username is already taken."
            )

        return value

    def validate_email(self, value):
        value = value.strip().lower()

        allowed_domains = [
            "jesperapps.in",
            "ap.averydennison.com",
        ]

        # Extract domain
        try:
            domain = value.split("@")[1]
        except IndexError:
            raise serializers.ValidationError(
                "Enter a valid email address."
            )

        if domain not in allowed_domains:
            raise serializers.ValidationError(
                "Only jesperapps.in and ap.averydennison.com email addresses are allowed."
            )

        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "Email already exists. Please use a different email address."
            )

        return value

    def validate(self, attrs):
        username = attrs.get("username", "") or ""
        password = attrs.get("password1")
        password2 = attrs.get("password2")

        errors = {}

        # Password match
        if password != password2:
            errors["password2"] = ["Passwords do not match."]

        if password:
            if len(password) < 8:
                errors.setdefault("password1", []).append(
                    "Password must be at least 8 characters long."
                )

            if not re.search(r"[A-Z]", password):
                errors.setdefault("password1", []).append(
                    "Password must contain at least one uppercase letter."
                )

            if not re.search(r"[a-z]", password):
                errors.setdefault("password1", []).append(
                    "Password must contain at least one lowercase letter."
                )

            if not re.search(r"[0-9]", password):
                errors.setdefault("password1", []).append(
                    "Password must contain at least one number."
                )

            if not re.search(r"[!@#$%^&*()_\-+=]", password):
                errors.setdefault("password1", []).append(
                    "Password must contain at least one special character (!@#$%^&*()_-+=)."
                )

            uname = username.lower()
            pwd = password.lower()

            if uname and uname in pwd:
                errors.setdefault("password1", []).append(
                    "Password should not contain or be similar to your username."
                )

            if uname and uname[::-1] in pwd:
                errors.setdefault("password1", []).append(
                    "Password should not contain your username in reversed form."
                )

            if uname and abs(len(uname) - len(pwd)) <= 2 and uname[:3] in pwd:
                errors.setdefault("password1", []).append(
                    "Password is too similar to your username."
                )

        if errors:
            raise serializers.ValidationError(errors)

        return attrs