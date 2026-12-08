from django.contrib import admin

from .models import NoteAttachment, Post, Vote


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ["title", "kind", "author", "score", "comment_count", "created_at", "is_removed"]
    list_filter = ["kind", "is_removed"]
    search_fields = ["title"]
    # Denormalized counters belong to services.py; editing them here would drift them.
    readonly_fields = ["score", "comment_count", "attachment_count", "created_at", "edited_at"]


@admin.register(NoteAttachment)
class NoteAttachmentAdmin(admin.ModelAdmin):
    """Read-only. Remove files through the site so the post's count stays right."""

    list_display = ["filename", "content_type", "size", "uploader", "post", "created_at"]
    search_fields = ["filename", "sha256"]
    # Never load or show the file bytes in the admin.
    exclude = ["data"]
    readonly_fields = [
        "post",
        "uploader",
        "filename",
        "content_type",
        "size",
        "sha256",
        "created_at",
    ]

    def get_queryset(self, request):
        return super().get_queryset(request).defer("data")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Vote)
class VoteAdmin(admin.ModelAdmin):
    list_display = ["user", "target_type", "target_id", "value"]
