"""The notifications page, and the forms on it. Every view is for the signed-in student only."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import services
from .forms import ReminderForm


def _page(request: HttpRequest, form: ReminderForm, status: int = 200) -> HttpResponse:
    box = services.inbox(request.user)
    response = render(
        request, "notifications/inbox.html", {"inbox": box, "form": form}, status=status
    )
    # Shown once as "New", then read: the next visit shows them as seen.
    services.mark_read(request.user, box.notifications)
    return response


@login_required
def inbox(request: HttpRequest) -> HttpResponse:
    return _page(request, ReminderForm())


@require_POST
@login_required
def reminder_create(request: HttpRequest) -> HttpResponse:
    form = ReminderForm(request.POST)
    if not form.is_valid():
        return _page(request, form, status=400)
    try:
        services.add_reminder(request.user, **form.cleaned_data)
    except services.TooManyReminders:
        form.add_error(None, "You have 50 reminders waiting. Finish a few first.")
        return _page(request, form, status=400)
    messages.success(request, "Reminder set.")
    return redirect("notifications:inbox")


@require_POST
@login_required
def reminder_done(request: HttpRequest, reminder_id: str) -> HttpResponse:
    if not services.finish_reminder(request.user, reminder_id):
        raise Http404("No such reminder.")
    return redirect("notifications:inbox")
