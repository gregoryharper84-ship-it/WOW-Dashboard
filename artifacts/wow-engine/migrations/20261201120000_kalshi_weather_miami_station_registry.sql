-- Miami hourly Kalshi Weather Index member-station registry.
-- Existing station history is append-only; this migration only inserts versioned metadata.
-- Sensor model / installation dates remain explicitly unknown until authoritative evidence is obtained.

insert into public.wow_kalshi_weather_stations (
  station_profile_id,
  station_id,
  source_family,
  source_identifier,
  station_name,
  timezone_name,
  metadata_effective_from,
  observed_at,
  station_metadata,
  metadata_sha256,
  can_execute
)
values
(
  'miami-index-member-kmia-20261201',
  'KMIA',
  'KALSHI_WEATHER_INDEX_MEMBER',
  'KMIA1M',
  'Miami International Airport',
  'America/New_York',
  '2025-06-09T00:00:00Z',
  clock_timestamp(),
  jsonb_build_object(
    'index_member_station_id', 'KMIA1M',
    'latitude', 25.7954,
    'longitude', -80.2901,
    'elevation_ft', 9.3,
    'station_system', 'ASOS',
    'observation_feed', 'hf_asos',
    'fallback_feed', 'metar',
    'sensor_model', null,
    'sensor_installation_effective_dates', null,
    'sensor_metadata_status', 'PARTIAL_NOT_FULLY_VERIFIED',
    'role', 'INDEX_MEMBER_ONLY',
    'settlement_authority', false,
    'settlement_source_family', 'KALSHI_WEATHER_INDEX',
    'product_id', 'MIAWINDEX',
    'weight', 0.2,
    'metadata_effective_from_basis', 'SOURCE_DOCUMENT_DATE_NOT_SENSOR_INSTALL_DATE',
    'metadata_source', 'NWS_TAF_SITES_2025-06-09',
    'metadata_source_url', 'https://www.weather.gov/media/aviation/NWS%20TAF%20Sites.pdf',
    'rights_note', 'Do not use embedded upstream observations as a direct predictive feed without separate rights verification'
  ),
  null,
  false
),
(
  'miami-index-member-kopf-20261201',
  'KOPF',
  'KALSHI_WEATHER_INDEX_MEMBER',
  'KOPF1M',
  'Opa-Locka Executive Airport',
  'America/New_York',
  '2025-06-09T00:00:00Z',
  clock_timestamp(),
  jsonb_build_object(
    'index_member_station_id', 'KOPF1M',
    'latitude', 25.9074,
    'longitude', -80.2782,
    'elevation_ft', 8.0,
    'station_system', 'ASOS',
    'observation_feed', 'hf_asos',
    'fallback_feed', 'metar',
    'sensor_model', null,
    'sensor_installation_effective_dates', null,
    'sensor_metadata_status', 'PARTIAL_NOT_FULLY_VERIFIED',
    'role', 'INDEX_MEMBER_ONLY',
    'settlement_authority', false,
    'settlement_source_family', 'KALSHI_WEATHER_INDEX',
    'product_id', 'MIAWINDEX',
    'weight', 0.2,
    'metadata_effective_from_basis', 'SOURCE_DOCUMENT_DATE_NOT_SENSOR_INSTALL_DATE',
    'metadata_source', 'NWS_TAF_SITES_2025-06-09',
    'metadata_source_url', 'https://www.weather.gov/media/aviation/NWS%20TAF%20Sites.pdf',
    'rights_note', 'Do not use embedded upstream observations as a direct predictive feed without separate rights verification'
  ),
  null,
  false
),
(
  'miami-index-member-kfll-20261201',
  'KFLL',
  'KALSHI_WEATHER_INDEX_MEMBER',
  'KFLL1M',
  'Fort Lauderdale-Hollywood International Airport',
  'America/New_York',
  '2025-06-09T00:00:00Z',
  clock_timestamp(),
  jsonb_build_object(
    'index_member_station_id', 'KFLL1M',
    'latitude', 26.0717,
    'longitude', -80.1497,
    'elevation_ft', 65.0,
    'station_system', 'ASOS',
    'observation_feed', 'hf_asos',
    'fallback_feed', 'metar',
    'sensor_model', null,
    'sensor_installation_effective_dates', null,
    'sensor_metadata_status', 'PARTIAL_NOT_FULLY_VERIFIED',
    'role', 'INDEX_MEMBER_ONLY',
    'settlement_authority', false,
    'settlement_source_family', 'KALSHI_WEATHER_INDEX',
    'product_id', 'MIAWINDEX',
    'weight', 0.2,
    'metadata_effective_from_basis', 'SOURCE_DOCUMENT_DATE_NOT_SENSOR_INSTALL_DATE',
    'metadata_source', 'NWS_TAF_SITES_2025-06-09',
    'metadata_source_url', 'https://www.weather.gov/media/aviation/NWS%20TAF%20Sites.pdf',
    'rights_note', 'Do not use embedded upstream observations as a direct predictive feed without separate rights verification'
  ),
  null,
  false
),
(
  'miami-index-member-kfxe-20261201',
  'KFXE',
  'KALSHI_WEATHER_INDEX_MEMBER',
  'KFXE1M',
  'Fort Lauderdale Executive Airport',
  'America/New_York',
  '2025-06-09T00:00:00Z',
  clock_timestamp(),
  jsonb_build_object(
    'index_member_station_id', 'KFXE1M',
    'latitude', 26.1973,
    'longitude', -80.1707,
    'elevation_ft', 13.4,
    'station_system', 'ASOS',
    'observation_feed', 'hf_asos',
    'fallback_feed', 'metar',
    'sensor_model', null,
    'sensor_installation_effective_dates', null,
    'sensor_metadata_status', 'PARTIAL_NOT_FULLY_VERIFIED',
    'role', 'INDEX_MEMBER_ONLY',
    'settlement_authority', false,
    'settlement_source_family', 'KALSHI_WEATHER_INDEX',
    'product_id', 'MIAWINDEX',
    'weight', 0.2,
    'metadata_effective_from_basis', 'SOURCE_DOCUMENT_DATE_NOT_SENSOR_INSTALL_DATE',
    'metadata_source', 'NWS_TAF_SITES_2025-06-09',
    'metadata_source_url', 'https://www.weather.gov/media/aviation/NWS%20TAF%20Sites.pdf',
    'rights_note', 'Do not use embedded upstream observations as a direct predictive feed without separate rights verification'
  ),
  null,
  false
),
(
  'miami-index-member-kpmp-20261201',
  'KPMP',
  'KALSHI_WEATHER_INDEX_MEMBER',
  'KPMP1M',
  'Pompano Beach Airpark',
  'America/New_York',
  '2025-10-02T00:00:00Z',
  clock_timestamp(),
  jsonb_build_object(
    'index_member_station_id', 'KPMP1M',
    'latitude', 26.2473333333,
    'longitude', -80.1111666667,
    'elevation_ft', 19.0,
    'station_system', 'ASOS',
    'observation_feed', 'hf_asos',
    'fallback_feed', 'metar',
    'sensor_model', null,
    'sensor_installation_effective_dates', null,
    'sensor_metadata_status', 'PARTIAL_NOT_FULLY_VERIFIED',
    'role', 'INDEX_MEMBER_ONLY',
    'settlement_authority', false,
    'settlement_source_family', 'KALSHI_WEATHER_INDEX',
    'product_id', 'MIAWINDEX',
    'weight', 0.2,
    'metadata_effective_from_basis', 'SOURCE_DOCUMENT_EFFECTIVE_DATE_NOT_SENSOR_INSTALL_DATE',
    'metadata_source', 'FAA_CHART_SUPPLEMENT_2025-10-02',
    'metadata_source_url', 'https://aeronav.faa.gov/Upload_313-d/supplements/CS_SE_20251002.pdf',
    'coordinate_source_url', 'https://aeronav.faa.gov/Upload_313-d/supplements/CS_SE_20251002.pdf',
    'elevation_source_url', 'https://aeronav.faa.gov/Upload_313-d/supplements/CS_SE_20251002.pdf',
    'corroborating_elevation_source_url', 'https://aeronav.faa.gov/d-tpp/2612/05972L15.PDF',
    'weather_data_source', 'ASOS',
    'rights_note', 'Do not use embedded upstream observations as a direct predictive feed without separate rights verification'
  ),
  null,
  false
)
on conflict (station_profile_id) do nothing;

do $$
declare
  v_count integer;
begin
  select count(*)
    into v_count
  from public.wow_kalshi_weather_stations
  where source_family = 'KALSHI_WEATHER_INDEX_MEMBER'
    and source_identifier in ('KMIA1M', 'KOPF1M', 'KFLL1M', 'KFXE1M', 'KPMP1M')
    and can_execute = false;

  if v_count <> 5 then
    raise exception 'MIAMI_STATION_REGISTRY_SEED_INCOMPLETE: expected 5, observed %', v_count;
  end if;
end;
$$;
