from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm

from .serializers import SignUpSerializer


class SignUpForm(UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta:
        model = User
        fields = ["username", "email", "password1", "password2"]

    def clean(self):
        cleaned_data = super().clean()

        serializer = SignUpSerializer(data=cleaned_data)

        if not serializer.is_valid():
            for field, errors in serializer.errors.items():
                if isinstance(errors, list):
                    for error in errors:
                        self.add_error(field, error)
                else:
                    self.add_error(field, errors)

        return cleaned_data