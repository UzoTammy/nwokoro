from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import ListView, CreateView, UpdateView, DeleteView

from ..forms import InfoNoteForm, InfoNoteResolveForm
from ..models import InfoNote

SHOW = [('open', 'Open'), ('resolved', 'Resolved'), ('all', 'All')]


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_staff


class OwnNotesMixin(StaffRequiredMixin):
    """Only the user's own notes are found; anyone else's is a 404."""
    model = InfoNote
    success_url = reverse_lazy('infodesk-list')

    def get_queryset(self):
        return InfoNote.objects.filter(owner=self.request.user)


class InfoDeskListView(StaffRequiredMixin, ListView):
    """`?show=` open (default), resolved or all; `?priority=`, `?category=` and `?q=` narrow it.
    Open notes come most urgent first, resolved ones most recently resolved first."""
    model = InfoNote
    template_name = 'networth/infodesk.html'
    context_object_name = 'notes'

    def filters(self):
        params = self.request.GET
        show = params.get('show')
        priority, category = params.get('priority', ''), params.get('category', '')
        return {
            'show': show if show in dict(SHOW) else 'open',
            'priority': priority if priority in dict(InfoNote.PRIORITY_CHOICES) else '',
            'category': category if category in dict(InfoNote.CATEGORY_CHOICES) else '',
            'q': params.get('q', '').strip(),
        }

    def get_queryset(self):
        f = self.filters()
        notes = InfoNote.objects.filter(owner=self.request.user).without_files()
        if f['priority']:
            notes = notes.filter(priority=f['priority'])
        if f['category']:
            notes = notes.filter(category=f['category'])
        if f['q']:
            notes = notes.filter(Q(title__icontains=f['q']) | Q(content__icontains=f['q'])
                                 | Q(resolution_note__icontains=f['q']))
        if f['show'] == 'open':
            return notes.open().by_urgency()
        if f['show'] == 'resolved':
            return notes.filter(status='resolved').order_by('-resolved_at', '-created_at')
        return notes.order_by('-created_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        f = self.filters()
        mine = InfoNote.objects.filter(owner=self.request.user).without_files()
        open_notes = list(mine.open())
        month_start = timezone.localdate().replace(day=1)
        context.update(
            filters=f, show_choices=SHOW, filtered=bool(f['priority'] or f['category'] or f['q']),
            priority_choices=InfoNote.PRIORITY_CHOICES, category_choices=InfoNote.CATEGORY_CHOICES,
            open_count=len(open_notes),
            in_progress_count=sum(n.status == 'in_progress' for n in open_notes),
            stale_count=sum(n.is_stale for n in open_notes),
            resolved_this_month=mine.filter(status='resolved', resolved_at__date__gte=month_start).count(),
            open_by_category=[(label, sum(n.category == value for n in open_notes))
                              for value, label in InfoNote.CATEGORY_CHOICES],
            stale_days=InfoNote.STALE_DAYS)
        return context


class InfoNoteFormMixin(StaffRequiredMixin):
    template_name = 'networth/infodesk_form.html'
    form_class = InfoNoteForm
    success_url = reverse_lazy('infodesk-list')

    def form_valid(self, form):
        note = form.apply_attachment(form.save(commit=False))
        if note.status == 'resolved' and not note.resolved_at:
            note.resolved_at = timezone.now()
        elif note.status != 'resolved':
            note.resolved_at = None
        note.save()
        self.object = note
        messages.success(self.request, self.done)
        return redirect(self.get_success_url())


class InfoNoteCreateView(InfoNoteFormMixin, CreateView):
    model = InfoNote
    done = 'Note added.'

    def get_initial(self):
        initial = super().get_initial()
        category = self.request.GET.get('category')
        if category in dict(InfoNote.CATEGORY_CHOICES):
            initial['category'] = category
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['instance'] = InfoNote(owner=self.request.user)
        return kwargs


class InfoNoteUpdateView(InfoNoteFormMixin, OwnNotesMixin, UpdateView):
    done = 'Note updated.'


class InfoNoteResolveView(OwnNotesMixin, UpdateView):
    form_class = InfoNoteResolveForm
    template_name = 'networth/infodesk_resolve.html'

    def form_valid(self, form):
        note = form.apply_attachment(form.save(commit=False))
        note.status = 'resolved'
        note.resolved_at = timezone.now()
        note.save()
        messages.success(self.request, f'"{note.title}" resolved.')
        return redirect(self.success_url)


class InfoNoteStartView(OwnNotesMixin, View):
    """POST: mark a pending note in progress, or an in-progress one pending again."""

    def post(self, request, pk):
        note = get_object_or_404(self.get_queryset().without_files(), pk=pk)
        if note.status == 'pending':
            note.status = 'in_progress'
        elif note.status == 'in_progress':
            note.status = 'pending'
        note.save(update_fields=['status'])
        target = request.POST.get('next', '')
        if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
            target = reverse('infodesk-list')
        return redirect(target)


class InfoNoteAttachmentView(OwnNotesMixin, View):
    """The note's attachment, shown in the browser. Only the owner can open it."""

    def get(self, request, pk):
        note = get_object_or_404(self.get_queryset(), pk=pk)
        if not note.has_attachment or note.attachment_data is None:
            raise Http404
        response = HttpResponse(bytes(note.attachment_data), content_type=note.attachment_type)
        response['Content-Disposition'] = content_disposition_header(False, note.attachment_name)
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, max-age=0'
        return response


class InfoNoteDeleteView(OwnNotesMixin, DeleteView):

    def get(self, request, *args, **kwargs):
        return redirect('infodesk-list')

    def form_valid(self, form):
        messages.success(self.request, f'"{self.object.title}" deleted.')
        return super().form_valid(form)
