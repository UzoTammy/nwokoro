from django.urls import reverse_lazy
from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import UpdateView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

from account.models import Preference
from ..forms import NetworthPreferenceForm
from ..locations import add_location, location_usage, remove_location


class NetworthPreferenceView(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    """User-editable defaults for forecast rates, period, and email notifications."""
    template_name = 'networth/preference.html'
    form_class    = NetworthPreferenceForm
    success_url   = reverse_lazy('networth-preference')

    def test_func(self):
        return self.request.user.is_staff

    def get_object(self, queryset=None):
        pref, _ = Preference.objects.get_or_create(user=self.request.user)
        return pref

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['pref'] = self.get_object()
        usage = location_usage(self.request.user)
        context['locations'] = [dict(loc, records=usage[loc['code']])
                                for loc in context['pref'].locations]
        return context

    def post(self, request, *args, **kwargs):
        # The Locations card posts its own small forms; everything else is the main form.
        action = request.POST.get('location_action')
        if action == 'add':
            error = add_location(request.user, request.POST.get('code'), request.POST.get('name'))
            self._report(error, 'Location added.')
            return redirect('networth-preference')
        if action == 'remove':
            error = remove_location(request.user, request.POST.get('code'))
            self._report(error, 'Location removed.')
            return redirect('networth-preference')
        return super().post(request, *args, **kwargs)

    def _report(self, error, success):
        if error:
            messages.error(self.request, error)
        else:
            messages.success(self.request, success)

    def form_valid(self, form):
        messages.success(self.request, 'Preferences saved.')
        return super().form_valid(form)
