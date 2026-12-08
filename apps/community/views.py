"""
Feed pages. Views parse the request, call a service, and render.

Reading the feed is public for now, like the directories; Phase 2 puts the
whole site behind the college-email gate. Every write needs a signed-in user,
and ownership is checked in services.py.

Interactions follow the directories' contract: a plain form first, so it all
works with JavaScript off, with HTMX swapping partials on top. Voting is the
one HTMX fragment endpoint; everything else is a form post and a redirect.
"""

from collections.abc import Callable
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.template.defaultfilters import filesizeformat
from django.urls import NoReverseMatch, reverse
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from apps.catalog.models import Course, Professor

from . import services
from .forms import SORTS, CommentForm, FeedQuery, FeedQueryForm, PostForm, VoteForm
from .models import Comment, NoteAttachment, Post, PostKind


def login_url() -> str:
    """The sign-in page. Accounts (Phase 2) will add one; until then, the admin's."""
    for name in ("login", "accounts:login"):
        try:
            return reverse(name)
        except NoReverseMatch:
            continue
    return reverse("admin:login")


def login_required_for_feed(view: Callable) -> Callable:
    @wraps(view)
    def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.user.is_authenticated:
            return view(request, *args, **kwargs)
        if request.headers.get("HX-Request") == "true":
            # A redirect would be swapped into the page; tell htmx to navigate.
            response = HttpResponse(status=204)
            response["HX-Redirect"] = (
                f"{login_url()}?{urlencode({'next': reverse('community:feed')})}"
            )
            return response
        return redirect_to_login(request.get_full_path(), login_url())

    return wrapper


def _post_or_404(post_id: str) -> Post:
    post = services.get_post(post_id)
    if post is None:
        raise Http404("No such post.")
    return post


def _page_url(query: FeedQuery, page_number: int) -> str:
    params = {k: v for k, v in query._asdict().items() if v and k != "page"}
    params["page"] = page_number
    return "?" + urlencode(params)


def _post_form(request: HttpRequest, **kwargs) -> PostForm:
    """
    The post form, bound on POST. Uploads are kept in memory only, so a request
    too large to hold arrives without its files; say so instead of silently
    dropping them. (Vercel would refuse anything much bigger anyway.)
    """
    if request.method != "POST":
        return PostForm(**kwargs)
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    too_big = length > settings.FILE_UPLOAD_MAX_MEMORY_SIZE
    form = PostForm(request.POST, None if too_big else request.FILES, **kwargs)
    if too_big:
        form.is_valid()
        form.add_error(
            "attachments",
            "Those files add up to more than "
            f"{filesizeformat(settings.NOTES_MAX_REQUEST_BYTES)}. Attach fewer at a time.",
        )
    return form


def _save_or_explain(form: PostForm, save: Callable[[], Post]) -> Post | None:
    """Run a save; a limit hit in services (quota, daily cap) becomes a form error."""
    try:
        return save()
    except ValidationError as error:
        form.add_error("attachments" if form.cleaned_data.get("attachments") else None, error)
        return None


# -- reading ---------------------------------------------------------------
def feed(request: HttpRequest) -> HttpResponse:
    query = FeedQueryForm(request.GET).to_query()
    # A stale or mistyped professor slug or course code falls back to the whole
    # feed, like a bad sort.
    professor = services.get_professor(query.professor)
    if professor is None:
        query = query._replace(professor="")
    course = services.get_course(query.course)
    if course is None:
        query = query._replace(course="")
    posts = services.feed_posts(query, professor=professor, course=course)
    page = Paginator(posts, services.PAGE_SIZE).get_page(query.page)
    my_votes = services.votes_by(request.user, page.object_list)
    rows = [{"post": p, "my_vote": my_votes.get(p.pk, 0)} for p in page.object_list]

    context = {
        "query": query,
        "rows": rows,
        "page_obj": page,
        "total": page.paginator.count,
        "sorts": SORTS,
        "kinds": PostKind.choices,
        "professor": professor,
        "course": course,
        "about": _about(professor=professor, course=course),
        "is_filtered": bool(query.q or query.kind or query.tag or professor or course),
        "clear_url": reverse("community:feed"),
        "prev_url": _page_url(query, page.previous_page_number()) if page.has_previous() else None,
        "next_url": _page_url(query, page.next_page_number()) if page.has_next() else None,
        "login_url": login_url(),
    }
    is_htmx = request.headers.get("HX-Request") == "true"
    is_restore = request.headers.get("HX-History-Restore-Request") == "true"
    template = (
        "community/partials/feed_results.html"
        if is_htmx and not is_restore
        else "community/feed.html"
    )
    return render(request, template, context)


def _detail_context(request: HttpRequest, post: Post, form: CommentForm | None = None) -> dict:
    authors = services.comment_authors(post)
    comments = [
        {
            "comment": c,
            "author_name": services.display_name(authors.get(c.author_id)),
            "can_remove": services.can_remove_comment(request.user, c),
        }
        for c in post.comments
    ]
    return {
        "post": post,
        "attachments": services.attachments_for(post) if not post.is_removed else [],
        "can_download": services.can_download(request.user, post),
        "can_remove_attachment": services.can_remove_attachment(request.user, post),
        "comments": comments,
        "comment_form": form or CommentForm(),
        "my_vote": services.votes_by(request.user, [post]).get(post.pk, 0),
        "can_edit": services.can_edit(request.user, post),
        "can_remove": services.can_remove(request.user, post),
        "is_own": request.user.is_authenticated and post.author_id == request.user.pk,
        "login_url": login_url(),
    }


def post_detail(request: HttpRequest, post_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    return render(request, "community/post_detail.html", _detail_context(request, post))


# -- writing ---------------------------------------------------------------
@login_required_for_feed
def post_create(request: HttpRequest) -> HttpResponse:
    # "Share notes" on the Notes filter links here with ?kind=notes preselected.
    kind = request.GET.get("kind")
    form = _post_form(request, initial={"kind": kind} if kind in PostKind.values else None)
    if request.method == "POST" and form.is_valid():
        post = _save_or_explain(
            form, lambda: services.create_post(author=request.user, **form.cleaned_data)
        )
        if post is not None:
            return redirect("community:post_detail", post_id=post.pk)
    return render(request, "community/post_form.html", {"form": form, "post": None})


def _about(*, professor: Professor | None = None, course: Course | None = None) -> dict | None:
    """What a thread is about, in the shape the templates draw: name, link, example title."""
    if professor is not None:
        return {
            "name": professor.full_name,
            "url": reverse("catalog:professor_detail", args=[professor.slug]),
            "placeholder": f"How are {professor.last_name}'s exams structured?",
        }
    if course is not None:
        return {
            "name": course.code,
            "url": reverse("catalog:course_detail", args=[course.slug]),
            "placeholder": f"Is {course.code} manageable alongside a part-time job?",
        }
    return None


def _thread_create(
    request: HttpRequest, *, professor: Professor | None = None, course: Course | None = None
) -> HttpResponse:
    """The shared body of the two "start a thread" views."""
    form = _post_form(request)
    if request.method == "POST" and form.is_valid():
        post = _save_or_explain(
            form,
            lambda: services.create_post(
                author=request.user, professor=professor, course=course, **form.cleaned_data
            ),
        )
        if post is not None:
            return redirect("community:post_detail", post_id=post.pk)
    context = {"form": form, "post": None, "about": _about(professor=professor, course=course)}
    return render(request, "community/post_form.html", context)


@login_required_for_feed
def professor_post_create(request: HttpRequest, slug: str) -> HttpResponse:
    """Start a thread about one professor. The slug comes from the URL, checked here."""
    professor = services.get_professor(slug)
    if professor is None:
        raise Http404("No such professor.")
    return _thread_create(request, professor=professor)


@login_required_for_feed
def course_post_create(request: HttpRequest, code: str) -> HttpResponse:
    """Start a thread about one course. The code ("CSC-240") comes from the URL, checked here."""
    course = services.get_course(code)
    if course is None:
        raise Http404("No such course.")
    return _thread_create(request, course=course)


@login_required_for_feed
def post_edit(request: HttpRequest, post_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    if not services.can_edit(request.user, post):
        raise PermissionDenied
    initial = {
        "kind": post.kind,
        "title": post.title,
        "body": post.body,
        "tags": ", ".join(post.tags),
    }
    form = _post_form(request, initial=initial, has_attachments=bool(post.attachment_count))
    if request.method == "POST" and form.is_valid():
        saved = _save_or_explain(
            form, lambda: services.edit_post(request.user, post, **form.cleaned_data)
        )
        if saved is not None:
            return redirect("community:post_detail", post_id=post.pk)
    context = {"form": form, "post": post, "attachments": services.attachments_for(post)}
    return render(request, "community/post_form.html", context)


@require_POST
@login_required_for_feed
def post_remove(request: HttpRequest, post_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    services.remove_post(request.user, post)
    return redirect("community:post_detail", post_id=post.pk)


@require_POST
@login_required_for_feed
def comment_create(request: HttpRequest, post_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    form = CommentForm(request.POST)
    if not form.is_valid():
        context = _detail_context(request, post, form)
        return render(request, "community/post_detail.html", context, status=400)
    comment = services.add_comment(request.user, post, form.cleaned_data["body"])
    return redirect(
        reverse("community:post_detail", args=[post.pk]) + f"#comment-{comment.comment_id}"
    )


@require_POST
@login_required_for_feed
def comment_remove(request: HttpRequest, post_id: str, comment_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    try:
        services.remove_comment(request.user, post, comment_id)
    except Comment.DoesNotExist:
        raise Http404("No such comment.") from None
    return redirect(reverse("community:post_detail", args=[post.pk]) + "#comments")


@require_POST
@login_required_for_feed
def post_vote(request: HttpRequest, post_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    form = VoteForm(request.POST)
    if not form.is_valid():
        return HttpResponse("Invalid vote.", status=400)
    value = form.cleaned_data["value"]
    services.cast_vote(request.user, post, value)

    if request.headers.get("HX-Request") == "true":
        return render(request, "community/partials/vote.html", {"post": post, "my_vote": value})
    next_url = form.cleaned_data["next"]
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = reverse("community:post_detail", args=[post.pk])
    return redirect(next_url)


# -- attachments -----------------------------------------------------------
@require_GET
@login_required_for_feed
def attachment_download(request: HttpRequest, post_id: str, attachment_id: str) -> HttpResponse:
    """
    Send one attached file, as a download only.

    Every header here is a layer of defence in case a harmful file ever got
    past attachments.clean_upload:

    * ``Content-Disposition: attachment`` — the browser saves the file instead
      of opening it on our domain, so it can't run as part of RamHub.
    * ``X-Content-Type-Options: nosniff`` — the browser must believe our
      Content-Type rather than guess one (e.g. "this looks like HTML").
    * ``Content-Security-Policy: default-src 'none'; sandbox`` — even if it
      were displayed, it could load nothing, run nothing, and has no origin.
    * ``Cache-Control: private, no-store`` — shared caches and proxies never
      keep a copy; files are for signed-in students only.
    * ``Cross-Origin-Resource-Policy: same-origin`` — other sites can't embed
      or hotlink the file.
    """
    attachment = services.attachment_for_download(request.user, post_id, attachment_id)
    if attachment is None:
        raise Http404("No such file.")
    response = HttpResponse(bytes(attachment.data), content_type=attachment.content_type)
    response["Content-Disposition"] = content_disposition_header(
        as_attachment=True, filename=attachment.filename
    )
    response["Content-Length"] = str(len(attachment.data))
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Download-Options"] = "noopen"
    return response


@require_POST
@login_required_for_feed
def attachment_remove(request: HttpRequest, post_id: str, attachment_id: str) -> HttpResponse:
    post = _post_or_404(post_id)
    try:
        services.remove_attachment(request.user, post, attachment_id)
    except NoteAttachment.DoesNotExist:
        raise Http404("No such file.") from None
    return redirect(reverse("community:post_detail", args=[post.pk]) + "#attachments")
