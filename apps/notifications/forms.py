from datetime import timedelta

from django import forms
from django.utils import timezone

from .models import Reminder

# Further ahead than this is almost always a typo in the year.
REMINDER_HORIZON = timedelta(days=365)
DATETIME_INPUT_FORMAT = "%Y-%m-%dT%H:%M"


class ReminderForm(forms.ModelForm):
    class Meta:
        model = Reminder
        fields = ["text", "due_at"]
        labels = {"text": "Remind me to", "due_at": "When"}
        widgets = {
            "text": forms.TextInput(attrs={"placeholder": "Register for spring classes"}),
            "due_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format=DATETIME_INPUT_FORMAT
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean_text(self) -> str:
        text = " ".join(self.cleaned_data["text"].split())
        if not text:
            raise forms.ValidationError("Say what to remind you about.")
        return text

    def clean_due_at(self):
        due_at = self.cleaned_data["due_at"]
        now = timezone.now()
        if due_at <= now:
            raise forms.ValidationError("Pick a time that hasn't passed yet.")
        if due_at > now + REMINDER_HORIZON:
            raise forms.ValidationError("Reminders can be set up to a year ahead.")
        return due_at
