import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.mail import EmailMessage
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView
from django_weasyprint import WeasyTemplateResponseMixin

from ..projection import forecast

PART_LABELS = [('savings', 'Savings'), ('investment', 'Investments'), ('stock', 'Stocks'),
               ('business', 'Business'), ('fixed_asset', 'Fixed assets'), ('liability', 'Liabilities')]


class StaffOnlyMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_staff


class ForecastView(StaffOnlyMixin, TemplateView):
    """The forecast for the period and rates in the query (`period`/`unit` or `months`,
    `rate_inv`, `rate_stock`, `rate_biz`, `rate_fa`), defaulting to Preferences."""
    template_name = 'networth/forecast.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        data = forecast(self.request.user, self.request.GET)
        context.update(data)
        if data.get('no_data'):
            return context
        for error in data['errors']:
            messages.warning(self.request, error)

        a, d = data['assumptions'], data['defaults']
        context['rate_fields'] = [(key, label, getattr(a, key), getattr(d, key))
                                  for key, label in a.LABELS.items()]
        growth = data['growth_rates']
        context['breakdown'] = [
            {'part': part, 'label': label, 'rate': growth.get(part), 'now': data['current'][part],
             'then': data['projected'][part], 'change': data['projected'][part] - data['current'][part]}
            for part, label in PART_LABELS]
        return context


class ForecastPDFView(StaffOnlyMixin, WeasyTemplateResponseMixin, TemplateView):
    template_name = 'networth/forecast_pdf.html'
    pdf_attachment = True

    @property
    def pdf_filename(self):
        return f'forecast_report_{datetime.date.today():%Y%m%d}.pdf'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(forecast(self.request.user, self.request.GET))
        return context


class ForecastEmailView(StaffOnlyMixin, View):
    """POST: email the forecast PDF, for the posted assumptions, to the user's address."""

    def post(self, request, *args, **kwargs):
        import weasyprint

        user = request.user
        data = forecast(user, request.POST)
        back = reverse('networth-forecast') + (f"?{data['query']}" if 'query' in data else '')
        if data.get('no_data'):
            messages.error(request, 'There is no net worth record to forecast from yet.')
            return redirect(back)
        if not user.email:
            messages.error(request, 'Your account has no email address to send the report to.')
            return redirect(back)

        html = render_to_string('networth/forecast_pdf.html', dict(data, user=user), request=request)
        try:
            pdf = weasyprint.HTML(string=html, base_url=request.build_absolute_uri('/')).write_pdf()
        except Exception as exc:  # report it on the page rather than as a server error
            messages.error(request, f'The PDF could not be made: {exc}')
            return redirect(back)

        today, months = data['report_date'], data['months']
        current, projected = data['current'], data['projected']
        change = projected['gain']
        body = (
            f'Dear {user.username},\n\n'
            f'Attached is your {months}-month net worth forecast.\n\n'
            f'  Report date : {today:%d %B %Y}\n'
            f'  Target date : {data["end_date"]:%d %B %Y}\n'
            f'  Net worth now      : {current["networth"]:,.2f} {data["currency"]}\n'
            f'  Projected net worth: {projected["networth"]:,.2f} {data["currency"]}\n'
            f'  Change             : {"+" if change >= 0 else "-"}{abs(change):,.2f} {data["currency"]}'
            + (f' ({projected["gain_pct"]}%)' if projected['gain_pct'] is not None else '') + '\n\n'
            'This is a projection from the assumptions in the attached report.\n'
        )
        try:
            email = EmailMessage(subject=f'Net Worth Forecast, {today:%d %b %Y}', body=body, to=[user.email])
            email.attach(f'forecast_report_{today:%Y%m%d}.pdf', pdf, 'application/pdf')
            email.send()
        except Exception as exc:
            messages.error(request, f'The email could not be sent: {exc}')
            return redirect(back)
        messages.success(request, f'Forecast sent to {user.email}.')
        return redirect(back)
