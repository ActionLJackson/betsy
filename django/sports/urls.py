#!/usr/bin/env python3
from django.urls import path
from django.views.generic import RedirectView
from . import views

urlpatterns = [
    path('', views.board, name='board'),
    path('historical/', views.historical_board, name='board_historical'),
    path('historical/beta/', views.historical_board_beta, name='board_historical_beta'),
    path('signup/', views.signup, name='signup'),
    path('forgot-password/', views.forgot_password, name='forgot_password'),
    path('reset-password/', views.reset_password, name='reset_password'),
    path('vip/', views.board, name='board_vip'),
    path('historical/vip/', views.historical_board, name='board_historical_vip'),
    path('decision-tree/glossary/', views.decision_tree_glossary, name='decision_tree_glossary'),
    path('live-shot-quality/glossary/', views.live_shot_quality_glossary, name='live_shot_quality_glossary'),
    path('nhl-live/glossary/', RedirectView.as_view(pattern_name='live_shot_quality_glossary', permanent=False)),
    path('live-intermission/glossary/', RedirectView.as_view(pattern_name='live_shot_quality_glossary', permanent=False)),
    path('glossary/', views.public_glossary, name='public_glossary'),
    path('decision-trees/glossary/', RedirectView.as_view(pattern_name='decision_tree_glossary', permanent=False)),
    path('betsy-picks/', views.betsy_picks, name='betsy_picks'),
    path('betsy-picks/vip/', views.betsy_picks, name='betsy_picks_vip'),
    path('betsys-picks/', RedirectView.as_view(pattern_name='betsy_picks', permanent=False)),
    path('picks/', RedirectView.as_view(pattern_name='betsy_picks', permanent=False)),
    path('vsin/', views.vsin_picks, name='vsin_picks'),
    path('vsin/vip/', views.vsin_picks, name='vsin_picks_vip'),
    path('props/', views.props_board, name='props_board'),
    path('props/sync-dk/', views.props_sync_dk, name='props_sync_dk'),
    path('vsin/refresh/', views.vsin_refresh_picks, name='vsin_refresh_picks'),
    path('scores/refresh/', views.refresh_live_scores, name='refresh_live_scores'),
    path('vsin/<int:mid>/run-model/', views.vsin_run_model, name='vsin_run_model'),
    path('vsin/<int:mid>/analysis/', views.vsin_prop_analysis_detail, name='vsin_prop_analysis_detail'),
    path('queue/', views.analysis_queue, name='analysis_queue'),
    path('queue/results/', views.analysis_queue_results, name='analysis_queue_results'),
    path('sides/', views.my_view_list, name='my_view_list'),
    path('total/', views.my_view_list_total, name='my_view_list_total'),
    path('ten/', views.my_view_tennis, name='my_view_tennis'),
    path(
        'games/<int:sports_data_id>/',
        views.game_default_analysis_redirect,
        name='game_default_analysis_redirect',
    ),
    path(
        'games/<int:sports_data_id>/<str:market>/<str:pick>/',
        views.game_analysis_detail,
        name='game_analysis_detail',
    ),
    path(
        'bovada-bet/<int:sports_data_id>/',
        views.bovada_bet_prep,
        name='bovada_bet_prep',
    ),
    path(
        'underdog-bet/<int:mid>/',
        views.underdog_bet_prep,
        name='underdog_bet_prep',
    ),
    path(
        'underdog-bet/game/<int:sports_data_id>/',
        views.underdog_bet_prep_game,
        name='underdog_bet_prep_game',
    ),
    path(
        'analysis/<uuid:snapshot_id>/',
        views.analysis_snapshot_detail,
        name='analysis_snapshot_detail',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/continue-conversation/',
        views.continue_analysis_conversation,
        name='continue_analysis_conversation',
    ),
    path(
        'api/games/<int:sports_data_id>/continue-conversation/',
        views.continue_game_conversation,
        name='continue_game_conversation',
    ),
    path(
        'api/vsin/<int:mid>/continue-conversation/',
        views.continue_vsin_pick_conversation,
        name='continue_vsin_pick_conversation',
    ),
    path('api/consensus/', views.update_consensus, name='consensus_update'),
    path(
        'api/analysis/<uuid:snapshot_id>/status/',
        views.analysis_status,
        name='analysis_status',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/run/',
        views.run_all_analysis,
        name='run_all_analysis',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/providers/<str:provider>/retry/',
        views.retry_provider_analysis,
        name='retry_provider_analysis',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/regenerate-summary/',
        views.regenerate_analysis_summary,
        name='regenerate_analysis_summary',
    ),
    path(
        'api/games/<int:sports_data_id>/<str:market>/<str:pick>/run/',
        views.create_and_run_analysis,
        name='create_and_run_analysis',
    ),
    path(
        'api/board/ai-grade-good-candidates/',
        views.ai_grade_good_candidates,
        name='ai_grade_good_candidates',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/refresh-data/',
        views.refresh_game_data,
        name='refresh_game_data',
    ),
    path('admin/users/', views.user_management, name='user_management'),
    path('admin/tasks/', views.admin_tasks, name='admin_tasks'),
    path('admin/tasks/stream/', views.admin_tasks_stream, name='admin_tasks_stream'),

    path(
        'api/analysis/<uuid:snapshot_id>/cancel/',
        views.cancel_all_analysis,
        name='cancel_all_analysis',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/post-slack/',
        views.post_analysis_to_slack,
        name='post_analysis_to_slack',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/run-live-in-play/',
        views.run_live_in_play,
        name='run_live_in_play',
    ),
    path(
        'api/games/<int:sports_data_id>/run-live-in-play/',
        views.run_live_in_play_game,
        name='run_live_in_play_game',
    ),
    path(
        'api/analysis/<uuid:snapshot_id>/delete/',
        views.delete_analysis_snapshot,
        name='delete_analysis_snapshot',
    ),
    path(
        'api/games/<int:sports_data_id>/live-in-play/delete-all/',
        views.delete_all_live_in_play_game,
        name='delete_all_live_in_play_game',
    ),
    path(
        'api/live-in-play/<int:analysis_id>/delete/',
        views.delete_live_in_play_item,
        name='delete_live_in_play_item',
    ),
    path(
        'api/live-in-play/<int:analysis_id>/post-slack/',
        views.post_live_in_play_to_slack,
        name='post_live_in_play_to_slack',
    ),
    path(
        'api/ops/status/',
        views.ops_health_summary,
        name='ops_health_summary',
    ),
]
