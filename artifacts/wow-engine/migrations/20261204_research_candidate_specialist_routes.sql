-- WOW V17: declare exact controlling-specialist ownership for active
-- candidate_research_active prop routes across NBA, WNBA, NFL, and MLB.
--
-- Precedent:
--   - 20260916_mlb_pitcher_fantasy_score_specialist_route.sql
--   - 20260920_nfl_direct_prop_governed_activation.sql
--
-- This migration changes routing identity only. It does NOT promote any
-- candidate artifact, certify calibration, permit probability publication or
-- ranking, or enable wager execution. Fitted-artifact lifecycle/preflight
-- remains fail-closed for governed publication, and all unsupported routes
-- continue to return MODEL_UNAVAILABLE with can_execute = false.

begin;

create or replace function public.wow_controlling_specialist(
  p_sport text,
  p_prop_type text
)
returns jsonb
language plpgsql
immutable
set search_path to ''
as $function$
declare
  v_sport text := upper(trim(coalesce(p_sport,'')));
  v_key text := upper(regexp_replace(trim(coalesce(p_prop_type,'')), '[^A-Za-z0-9]+', '_', 'g'));
  v_controller text;
  v_supporting jsonb := '[]'::jsonb;
begin
  v_key := trim(both '_' from v_key);

  if v_sport='MLB' and v_key in (
    '1ST_INNING_PITCHES_THROWN',
    'FIRST_INNING_PITCHES_THROWN',
    '1ST_INNING_PITCH_COUNT',
    'FIRST_INNING_PITCH_COUNT'
  ) then
    v_controller := 'wow.mlb-first-inning-pitch-count-expert';
    v_supporting := jsonb_build_array('wow.mlb-pitcher-failure-path-expert');

  elsif v_sport='MLB' and v_key='PITCHING_OUTS' then
    v_controller := 'wow.mlb-pitcher-outs-workload-expert';

  elsif v_sport='MLB' and v_key in ('STRIKES_THROWN','BALLS_THROWN') then
    v_controller := 'wow.mlb-pitcher-pitch-composition-expert';

  elsif v_sport='MLB' and v_key='PLATE_APPEARANCES' then
    v_controller := 'wow.mlb-batter-plate-appearances-expert';

  elsif v_sport='MLB' and v_key='PITCHER_FANTASY_SCORE' then
    v_controller := 'wow.mlb-pitcher-fantasy-score-expert';

  elsif v_sport='MLB' and v_key='HITTER_FANTASY_SCORE' then
    v_controller := 'wow.mlb-hitter-fantasy-score-expert';

  elsif v_sport='MLB' and (
    v_key like '%STRIKEOUT%'
    or v_key like '%PITCH_COUNT%'
    or v_key like '%WALK%'
    or v_key like '%HIT_ALLOWED%'
    or v_key like '%RUN_ALLOWED%'
  ) then
    v_controller := 'wow.mlb-pitcher-failure-path-expert';

  elsif v_sport='WNBA' and v_key in (
    'POINTS',
    'REBOUNDS',
    'ASSISTS',
    'THREE_POINTERS_MADE'
  ) then
    v_controller := 'wow.wnba-player-prop-probability-expert';

  elsif v_sport='WNBA' and v_key in (
    'PRA',
    'POINTS_REBOUNDS',
    'POINTS_ASSISTS',
    'REBOUNDS_ASSISTS'
  ) then
    v_controller := 'wow.wnba-composite-prop-expert';

  elsif v_sport='WNBA' and v_key='FANTASY_SCORE' then
    v_controller := 'wow.wnba-dfs-fantasy-score-expert';

  elsif v_sport='NBA' and v_key in (
    'POINTS',
    'REBOUNDS',
    'ASSISTS',
    'PRA',
    'POINTS_REBOUNDS',
    'POINTS_ASSISTS',
    'REBOUNDS_ASSISTS'
  ) then
    v_controller := 'wow.nba-player-prop-probability-expert';

  elsif v_sport='NBA' and v_key='FANTASY_SCORE' then
    v_controller := 'wow.nba-dfs-fantasy-score-expert';

  elsif v_sport='NFL' and v_key in (
    'PASSING_YARDS',
    'RUSHING_YARDS',
    'RECEIVING_YARDS',
    'ANYTIME_TD'
  ) then
    v_controller := 'wow.nfl-player-prop-probability-expert';

  elsif v_sport='NFL' and v_key='FANTASY_SCORE' then
    v_controller := 'wow.nfl-dfs-fantasy-score-expert';

  else
    v_controller := 'MODEL_UNAVAILABLE';
  end if;

  return jsonb_build_object(
    'sport', v_sport,
    'canonical_prop_type', v_key,
    'controlling_specialist', v_controller,
    'supporting_specialists', v_supporting,
    'min_event_tree_simulations',
      case when v_controller='wow.mlb-first-inning-pitch-count-expert' then 25000 else null end,
    'can_execute', false
  );
end;
$function$;

comment on function public.wow_controlling_specialist(text,text) is
'V17 controlling-specialist router. Certified MLB/WNBA/NFL production routes plus explicitly declared NBA/WNBA/NFL/MLB candidate_research_active routes resolve to exact specialists; fitted-artifact lifecycle/preflight still governs scoring and publication, unsupported routes fail closed as MODEL_UNAVAILABLE, and can_execute=false.';

commit;
