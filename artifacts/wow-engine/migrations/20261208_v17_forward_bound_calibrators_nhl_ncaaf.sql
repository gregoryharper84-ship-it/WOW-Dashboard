-- Class C (calibrated lower bound for forward evidence) | #433 NHL and NCAAF moneyline
-- migration candidate, NOT APPLIED. Apply only with Greg's approval of the exact
-- PR head. Requires 20261208_v17_forward_evidence_bound_calibrator.sql (applied
-- 2026-12-08 18:08Z). Owner direction 2026-12-08 18:38 UTC (Greg): apply the
-- frozen lower bound and the past-games rule to every applicable sport.
--
-- Seeds two more frozen selected-side Wilson calibrators, the same method as
-- NCAAB_SELECTED_WILSON_LB_V1 (10 equal-count bins, 95% Wilson, nearest
-- raw_mean), each fitted only on its registered candidate's own chronological
-- calibration block. The untouched test block and all forward rows stay out of
-- the fit. Inserts only: no table, column, function, view or grant changes. The
-- existing guard validates each row and keeps it immutable. Bins and digests
-- equal data/forward_bound_calibrators/*.json.
--
-- Evidence only: nothing here publishes, ranks or executes. Rollback:
-- 20261208_v17_forward_bound_calibrators_nhl_ncaaf_rollback.sql, or unpin the
-- digest on the adapter (the rows are inert without the pin).

-- NCAAF: registration c8eab69f-6c3a-468d-98d0-f3688531f9f9, artifact 2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b.
insert into public.wow_v17_forward_bound_calibrators
  (bound_calibrator_id, registration_id, artifact_checksum, method, mapping, selected_side_rule,
   bins, bins_sha256, fit_provenance)
select 'NCAAF_SELECTED_WILSON_LB_V1', r.registration_id, r.artifact_checksum,
       'SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1', 'NEAREST_RAW_MEAN_V1', 'HIGHER_PROBABILITY_TEAM_TIES_HOME_V1',
       '[{"bin_index":0,"n":80,"raw_max":0.5270023405153407,"raw_mean":0.5134190341921425,"raw_min":0.5002085782747856,"wilson_lower":0.44119507889355963,"wilson_upper":0.6542231081528878,"wins":44},{"bin_index":1,"n":80,"raw_max":0.5607982215149279,"raw_mean":0.5416747093895844,"raw_min":0.5271902119070905,"wilson_lower":0.3225656178960177,"wilson_upper":0.5343071015343113,"wins":34},{"bin_index":2,"n":80,"raw_max":0.5923881487787566,"raw_mean":0.5769214563188194,"raw_min":0.5610590183199999,"wilson_lower":0.5281079450222215,"wilson_upper":0.7342920693555084,"wins":51},{"bin_index":3,"n":80,"raw_max":0.6288974646074937,"raw_mean":0.6103264012569242,"raw_min":0.592687009369835,"wilson_lower":0.47804040345890164,"wilson_upper":0.6889414238723812,"wins":47},{"bin_index":4,"n":80,"raw_max":0.6611839397258183,"raw_mean":0.6452159322332052,"raw_min":0.629237176622507,"wilson_lower":0.5793222425531256,"wilson_upper":0.7784959588710517,"wins":55},{"bin_index":5,"n":80,"raw_max":0.6938788213589027,"raw_mean":0.6762233936938717,"raw_min":0.6617313241414811,"wilson_lower":0.47804040345890164,"wilson_upper":0.6889414238723812,"wins":47},{"bin_index":6,"n":80,"raw_max":0.7275998438056914,"raw_mean":0.7123226526652058,"raw_min":0.6947501498766224,"wilson_lower":0.6451532538076602,"wilson_upper":0.8319376814245761,"wins":60},{"bin_index":7,"n":80,"raw_max":0.7745290517965043,"raw_mean":0.7503712083807608,"raw_min":0.7280183302339931,"wilson_lower":0.6451532538076602,"wilson_upper":0.8319376814245761,"wins":60},{"bin_index":8,"n":80,"raw_max":0.857039695758812,"raw_mean":0.8157678729414158,"raw_min":0.7793769725703505,"wilson_lower":0.7274245802116865,"wilson_upper":0.8927936355902206,"wins":66},{"bin_index":9,"n":80,"raw_max":0.9942899024575832,"raw_mean":0.9394702135992684,"raw_min":0.8581834540906098,"wilson_lower":0.8783772379535698,"wilson_upper":0.9803864454644556,"wins":76}]'::jsonb,
       '9dc570f8835b5f389a91780a62f91d3e2ce7666194af35942b780eb65c6fb3e7',
       '{"binding":{"artifact_checksum":"2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b","candidate_calibrator_method":"IDENTITY_RAW_PROBABILITY_V1","candidate_id":"d1b3acab-5d69-4b35-9beb-23cc2617a63f","cohort_role":"EVALUATION","league":"NCAAF","market_family":"OUTRIGHT_WINNER","model_artifact_version":"NCAAF_RESULT_FORM_LOGIT_V1_60df3006e7113030_95b9969e143c","registration_id":"c8eab69f-6c3a-468d-98d0-f3688531f9f9","sport":"NCAAF"},"builder":"artifacts/wow-engine/v17/forward_bound_calibrator.py::build_frozen","fit":{"block":"CANDIDATE_CHRONOLOGICAL_CALIBRATION_BLOCK","corpus":{"dataset_hash_matches_registered":true,"export_sha256":"19078b0b6bbe61cb9213ea2f3125e1d045481973ebd5317aece2b7374bc3908d","games":4483,"source":"wow_ncaaf_training_games where created_at <= candidate.created_at, the columns of ncaaf_result_form_candidate._load_games, ordered by (event_start_time, official_event_id)","training_rows":4001},"first_event_start":"2025-09-06T19:30:00+00:00","fit_dataset_hash":"60df3006e7113030210136d4bbadd90d3b572290627c5eb0c28ee4c7f5e8fc5b","forward_rows_used":false,"index_end_exclusive":3200,"index_start":2400,"last_event_start":"2026-08-29T23:00:00+00:00","n":800,"registered_training_dataset_hash":"60df3006e7113030210136d4bbadd90d3b572290627c5eb0c28ee4c7f5e8fc5b","rows_total":4001,"test_block_used":false},"frozen_file":"artifacts/wow-engine/data/forward_bound_calibrators/ncaaf_selected_wilson_lb_v1.json","max_bins":10,"replay_untouched_test_block":{"first_event_start":"2026-08-30T02:00:00+00:00","last_event_start":"2026-11-25T00:00:00+00:00","lower_bound_reliability_gap":0.13383562260912574,"mean_lower_bound":0.5940045771411864,"n":801,"raw_brier":0.17694144241673718,"registered_raw_brier":0.17694144241673718,"selected_hit_rate":0.7278401997503121},"wilson_z":1.959963984540054}'::jsonb
  from public.wow_v17_forward_evidence_registrations r
 where r.registration_id = 'c8eab69f-6c3a-468d-98d0-f3688531f9f9'
   and r.artifact_checksum = '2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b'
   and r.sport = 'NCAAF' and r.league = 'NCAAF' and r.market_family = 'OUTRIGHT_WINNER'
   and r.cohort_role = 'EVALUATION'
on conflict (bound_calibrator_id) do nothing;

do $$
begin
  if not exists (select 1 from public.wow_v17_forward_bound_calibrators
                  where bound_calibrator_id = 'NCAAF_SELECTED_WILSON_LB_V1'
                    and registration_id = 'c8eab69f-6c3a-468d-98d0-f3688531f9f9'
                    and artifact_checksum = '2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b'
                    and bins_sha256 = '9dc570f8835b5f389a91780a62f91d3e2ce7666194af35942b780eb65c6fb3e7') then
    raise exception 'FORWARD_BOUND_CALIBRATOR_SEED_FAILED';
  end if;
end;
$$;

-- NHL: registration 86fc62fd-7469-4971-9497-f9391b2efdd9, artifact f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506.
insert into public.wow_v17_forward_bound_calibrators
  (bound_calibrator_id, registration_id, artifact_checksum, method, mapping, selected_side_rule,
   bins, bins_sha256, fit_provenance)
select 'NHL_SELECTED_WILSON_LB_V1', r.registration_id, r.artifact_checksum,
       'SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1', 'NEAREST_RAW_MEAN_V1', 'HIGHER_PROBABILITY_TEAM_TIES_HOME_V1',
       '[{"bin_index":0,"n":123,"raw_max":0.5136013351558218,"raw_mean":0.5072077080585319,"raw_min":0.5000552544179938,"wilson_lower":0.37773514491043186,"wilson_upper":0.5513101366270298,"wins":57},{"bin_index":1,"n":123,"raw_max":0.5294481760663043,"raw_mean":0.5209418404859874,"raw_min":0.5136386137726813,"wilson_lower":0.41693104851720253,"wilson_upper":0.5909528090897461,"wins":62},{"bin_index":2,"n":123,"raw_max":0.5445758427139251,"raw_mean":0.5370126901404217,"raw_min":0.5295366560461565,"wilson_lower":0.4486898633729702,"wilson_upper":0.6222648550895681,"wins":66},{"bin_index":3,"n":123,"raw_max":0.5591944434478013,"raw_mean":0.5520593741709056,"raw_min":0.5448088699799513,"wilson_lower":0.4248372187528961,"wilson_upper":0.5988143540679501,"wins":63},{"bin_index":4,"n":123,"raw_max":0.5779842904115589,"raw_mean":0.5691791698984989,"raw_min":0.5593252331779597,"wilson_lower":0.4486898633729702,"wilson_upper":0.6222648550895681,"wins":66},{"bin_index":5,"n":123,"raw_max":0.5997146015940741,"raw_mean":0.5891539577050563,"raw_min":0.5780805837576579,"wilson_lower":0.4970054379328255,"wilson_upper":0.6685555718130971,"wins":72},{"bin_index":6,"n":122,"raw_max":0.6199404056736395,"raw_mean":0.6101204680988794,"raw_min":0.5997279187003137,"wilson_lower":0.5427490151750972,"wilson_upper":0.711539200329424,"wins":77},{"bin_index":7,"n":122,"raw_max":0.6474372916645874,"raw_mean":0.6326590089936387,"raw_min":0.6200938176853963,"wilson_lower":0.4932518930899179,"wilson_upper":0.6656782416004079,"wins":71},{"bin_index":8,"n":122,"raw_max":0.6834457653183825,"raw_mean":0.6646214164968239,"raw_min":0.6477734607916925,"wilson_lower":0.5678346242942165,"wilson_upper":0.7341326316174024,"wins":80},{"bin_index":9,"n":122,"raw_max":0.8494959159993767,"raw_mean":0.7175595618169803,"raw_min":0.6839009018728792,"wilson_lower":0.6707060180057385,"wilson_upper":0.8219773995342712,"wins":92}]'::jsonb,
       '1ba772ac819223737305cd3292b4e04d81addca924538ff6b18336bb05da63f7',
       '{"binding":{"artifact_checksum":"f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506","candidate_calibrator_method":"IDENTITY_RAW_PROBABILITY_V1","candidate_id":"d3f732ff-1214-4259-904b-175c33fe6ae6","cohort_role":"EVALUATION","league":"NHL","market_family":"OUTRIGHT_WINNER","model_artifact_version":"NHL_RS_LOGISTIC_V1-5528ab8891df79fd-b465c930454f","registration_id":"86fc62fd-7469-4971-9497-f9391b2efdd9","sport":"NHL"},"builder":"artifacts/wow-engine/v17/forward_bound_calibrator.py::build_frozen","fit":{"block":"CANDIDATE_CHRONOLOGICAL_CALIBRATION_BLOCK","corpus":{"ambiguous_same_instant_versions":0,"block_boundaries_between_distinct_start_times":true,"dataset_hash_matches_registered":false,"export_sha256":"3f22a321ee6f8ce8b261543077c195c23ddb279372262ecd2c4db2819e00ad9a","latest_rows":6128,"refit_reproduces_registered_artifact_exactly":true,"source":"latest version per official_event_id of wow_d1_training_rows where sport=''NHL'' and league=''NHL'' and model_family=''NHL_REGULAR_SEASON_LOGISTIC_V1'' and feature_schema_version=''NHL_REGULAR_SEASON_FEATURES_V1'' and created_at <= candidate.created_at (candidate_certification_evidence._all_rows bound); features projected in artifact feature_names order; ordered by (event_start_time UTC, official_event_id)","versions_read":18456},"first_event_start":"2024-04-19T02:30:00+00:00","fit_dataset_hash":"09239bc5705f89ffeca3a8dd2cec73326200f3d38919a093ae56f43fa72c8842","forward_rows_used":false,"index_end_exclusive":4902,"index_start":3676,"last_event_start":"2025-04-18T01:30:00+00:00","n":1226,"registered_training_dataset_hash":"5528ab8891df79fdea3b94982525158e2110ed697715dacef4e67ff76309728b","rows_total":6128,"test_block_used":false},"frozen_file":"artifacts/wow-engine/data/forward_bound_calibrators/nhl_selected_wilson_lb_v1.json","max_bins":10,"replay_untouched_test_block":{"first_event_start":"2025-10-18T23:00:00+00:00","last_event_start":"2026-04-17T02:00:00+00:00","lower_bound_reliability_gap":0.0781992683094927,"mean_lower_bound":0.4731873548552708,"n":1226,"raw_brier":0.2476691196012854,"registered_raw_brier":0.2476691196012854,"selected_hit_rate":0.5513866231647635},"wilson_z":1.959963984540054}'::jsonb
  from public.wow_v17_forward_evidence_registrations r
 where r.registration_id = '86fc62fd-7469-4971-9497-f9391b2efdd9'
   and r.artifact_checksum = 'f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506'
   and r.sport = 'NHL' and r.league = 'NHL' and r.market_family = 'OUTRIGHT_WINNER'
   and r.cohort_role = 'EVALUATION'
on conflict (bound_calibrator_id) do nothing;

do $$
begin
  if not exists (select 1 from public.wow_v17_forward_bound_calibrators
                  where bound_calibrator_id = 'NHL_SELECTED_WILSON_LB_V1'
                    and registration_id = '86fc62fd-7469-4971-9497-f9391b2efdd9'
                    and artifact_checksum = 'f412153941de7ffd1a867cbd5b8290df4154fd525c570d2705b55566a67fb506'
                    and bins_sha256 = '1ba772ac819223737305cd3292b4e04d81addca924538ff6b18336bb05da63f7') then
    raise exception 'FORWARD_BOUND_CALIBRATOR_SEED_FAILED';
  end if;
end;
$$;
