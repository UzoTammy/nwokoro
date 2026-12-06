
from django.urls import path
from .views import (
    NetworthHomeView, NetworthHistoryView, DashboardView, AnnualReportView, TransactionListView,
    ForecastView, ForecastPDFView, ForecastEmailView, NetworthPreferenceView,
    InvestmentListView, InvestmentCreateView, InvestmentDetailView,
    InvestmentRolloverView, InvestmentUpdateView,
    InvestmentTerminationView, StockListView,StockCreateView, StockDetailView, StockUpdateView,
    SavingListView, SavingCreateView, SavingDetailView, SavingUpdateView, SavingsConversionView,
    BusinessListView, BusinessCreateView, BusinessDetailView, BusinessUpdateView, BusinessLiquidateView, BusinessWithdrawView, BusinessInjectView, BusinessRevalueView, BusinessPlowBackView, BusinessDistributeView, BusinessReverseView,
    BusinessReCapitalizeView,
    FixedAssetListView, FixedAssetCreateView, FixedAssetDetailView, FixedAssetUpdateView,FixedAssetRentView,
    FixedAssetCollectRentView, FixedAssetStopRentView, FixedAssetRestoreRentView, FixedAssetUpdateRentView,
    ExternalFundHome, RewardFundView, RewardFundListView, InjectFundView, BorrowedFundView, SavingsCounterTransferView, InstitutionReportView,
                    PDFNetworthReport,
     LiabilityListView, LiabilityDetailView, LiabilityUpdateView, LiabilityRepayView,
     email_report_preview,
    InfoDeskListView, InfoNoteCreateView, InfoNoteUpdateView, InfoNoteResolveView, InfoNoteDeleteView,
    TutorialListView, TutorialDetailView, TutorialGrowthView, RiskScoreStudyView,
)


urlpatterns = [
    path('', NetworthHomeView.as_view(), name='networth-home'),
    path('history/', NetworthHistoryView.as_view(), name='networth-history'),
    path('dashboard/', DashboardView.as_view(), name='networth-dashboard'),
    path('annual/report/', AnnualReportView.as_view(), name='annual-report'),
    path('transactions/', TransactionListView.as_view(), name='transaction-list'),
    path('investment/list/', InvestmentListView.as_view(), name='investment-list'),
    path('investment/<int:pk>/create/', InvestmentCreateView.as_view(),
         name='networth-investment-create'),
    path('investment/<int:pk>/detail/', InvestmentDetailView.as_view(),
         name='networth-investment-detail'),
    path('investment/<int:pk>/update/', InvestmentUpdateView.as_view(),
         name='networth-investment-update'),
    path('investment/<int:pk>/rollover/', InvestmentRolloverView.as_view(),
         name='networth-investment-rollover'),
    path('investment/<int:pk>/terminate/', InvestmentTerminationView.as_view(),
         name='networth-investment-terminate'),

    path('stock/list/', StockListView.as_view(), name='stock-list'),
    path('stock/<int:pk>/create/', StockCreateView.as_view(),
         name='networth-stock-create'),
    path('stock/<int:pk>/detail/', StockDetailView.as_view(),
         name='networth-stock-detail'),
    path('stock/<int:pk>/update/', StockUpdateView.as_view(),
         name='networth-stock-update'),

    path('saving/list/', SavingListView.as_view(), name='savings-list'),
    path('saving/create/', SavingCreateView.as_view(),
         name='networth-saving-create'),
    path('saving/<int:pk>/detail/', SavingDetailView.as_view(),
         name='networth-saving-detail'),
    path('saving/<int:pk>/update/', SavingUpdateView.as_view(),
         name='networth-saving-update'),
    path('saving/conversion/', SavingsConversionView.as_view(),
         name='saving-conversion'),

    path('business/list/', BusinessListView.as_view(), name='business-list'),
    path('business/<int:pk>/create/', BusinessCreateView.as_view(),
         name='networth-business-create'),
    path('business/<int:pk>/detail/', BusinessDetailView.as_view(),
         name='networth-business-detail'),
    path('business/<int:pk>/update/', BusinessUpdateView.as_view(),
         name='networth-business-update'),
     path('business/<int:pk>/plow-back/', BusinessPlowBackView.as_view(),
         name='networth-business-plow-back'),
     path('business/<int:pk>/distribute/', BusinessDistributeView.as_view(),
         name='networth-business-distribute'),
     path('business/<int:pk>/liquate/', BusinessLiquidateView.as_view(),
         name='networth-business-liquidate'),
     path('business/<int:pk>/withdraw/', BusinessWithdrawView.as_view(),
         name='networth-business-withdraw'),
     path('business/<int:pk>/inject/', BusinessInjectView.as_view(),
         name='networth-business-inject'),
     path('business/<int:pk>/revalue/', BusinessRevalueView.as_view(),
         name='networth-business-revalue'),
     path('business/<int:pk>/reverse/<int:entry_pk>/', BusinessReverseView.as_view(),
         name='networth-business-reverse'),
     path('business/<int:pk>/re-capitalize/', BusinessReCapitalizeView.as_view(),
         name='networth-business-re-capitalize'),
     

    path('fixed-asset/list/', FixedAssetListView.as_view(), name='fixed-asset-list'), 
    path('fixed-asset/<int:pk>/create/', FixedAssetCreateView.as_view(),
     
         name='networth-fixed-asset-create'),
    path('fixed-asset/<int:pk>/detail/', FixedAssetDetailView.as_view(),
         name='networth-fixed-asset-detail'),
    path('fixed-asset/<int:pk>/update/', FixedAssetUpdateView.as_view(),
         name='networth-fixed-asset-update'),
     path('fixed-asset/<int:pk>/rent/', FixedAssetRentView.as_view(),
         name='networth-fixed-asset-rent'),
     path('fixed-asset/<int:pk>/rent/collect/', FixedAssetCollectRentView.as_view(),
         name='networth-fixed-asset-rent-collect'),
     path('fixed-asset/<int:pk>/rent/stop/', FixedAssetStopRentView.as_view(),
         name='networth-fixed-asset-rent-stop'),
     path('fixed-asset/<int:pk>/rent/restore/', FixedAssetRestoreRentView.as_view(),
         name='networth-fixed-asset-rent-restore'),
     path('fixed-asset/<int:pk>/rent/<int:rent_pk>/update/', FixedAssetUpdateRentView.as_view(),
         name='networth-fixed-asset-rent-update'),

     #liability
    path('liability/list', LiabilityListView.as_view(), name='liability-list'), 
    path('liability/<int:pk>/detail/', LiabilityDetailView.as_view(),
         name='networth-liability-detail'),
    path('liability/<int:pk>/update/', LiabilityUpdateView.as_view(),
         name='networth-liability-update'),
     path('liability/<int:pk>/repay/', LiabilityRepayView.as_view(),
         name='networth-liability-repay'),


    path('external-fund/home/', ExternalFundHome.as_view(),
         name='networth-external-fund-home'),

    path('reward/list/', RewardFundListView.as_view(),
         name='reward-list'),

    path('<int:pk>/reward-fund/', RewardFundView.as_view(),
         name='networth-reward-fund'),

    path('<int:pk>/inject-fund/', InjectFundView.as_view(),
         name='networth-inject-fund'),

    path('<int:pk>/borrow-fund/', BorrowedFundView.as_view(),
         name='networth-borrow-fund'),

    path('saving/counter-transfer/', SavingsCounterTransferView.as_view(),
         name='saving-counter-transfer'),

    path('institution-report', InstitutionReportView.as_view(),
         name='institution-report'),

    path('pdf/networth', PDFNetworthReport.as_view(), name='pdf-networth'),
    path('forecast/', ForecastView.as_view(), name='networth-forecast'),
    path('forecast/pdf/', ForecastPDFView.as_view(), name='forecast-pdf'),
    path('forecast/email/', ForecastEmailView.as_view(), name='forecast-email'),
    path('preference/', NetworthPreferenceView.as_view(), name='networth-preference'),

    # dev preview — only accessible when DEBUG=True
    path('dev/email-preview/', email_report_preview, name='email-report-preview'),

    # InfoDesk
    path('infodesk/', InfoDeskListView.as_view(), name='infodesk-list'),
    path('infodesk/create/', InfoNoteCreateView.as_view(), name='infodesk-create'),
    path('infodesk/<int:pk>/edit/', InfoNoteUpdateView.as_view(), name='infodesk-edit'),
    path('infodesk/<int:pk>/resolve/', InfoNoteResolveView.as_view(), name='infodesk-resolve'),
    path('infodesk/<int:pk>/delete/', InfoNoteDeleteView.as_view(), name='infodesk-delete'),

    # Learn — investment tutorials
    path('learn/', TutorialListView.as_view(), name='tutorial-list'),
    path('learn/risk-score/', RiskScoreStudyView.as_view(), name='risk-score-study'),
    path('learn/<slug:slug>/', TutorialDetailView.as_view(), name='tutorial-detail'),
    path('learn/<slug:slug>/grow/', TutorialGrowthView.as_view(), name='tutorial-growth'),
]
