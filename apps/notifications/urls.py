from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("notifications/", views.inbox, name="inbox"),
    path("notifications/reminders/", views.reminder_create, name="reminder_create"),
    path(
        "notifications/reminders/<str:reminder_id>/done/",
        views.reminder_done,
        name="reminder_done",
    ),
]
