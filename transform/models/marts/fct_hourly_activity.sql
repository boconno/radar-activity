-- The published grain mart: one row per recorded hour, counts only. Shares and averages
-- are formed downstream from these sums (presence share = present / presence frames;
-- people tracked = target frames / lab frames), so they stay right over any period.
with hours as (select * from {{ ref('stg_radar__hours') }}),

localised as (
    select
        *,
        timezone('{{ var("local_timezone") }}', timezone('UTC', hour_start_utc))
            as hour_start_local
    from hours
)

select
    hour_start_utc,
    hour_start_local,
    cast(hour_start_local as date) as activity_date,
    cast(hour(hour_start_local) as integer) as local_hour,
    frames,
    lab_frames,
    presence_frames,
    present_frames,
    target_frames,
    skipped_frames
from localised
