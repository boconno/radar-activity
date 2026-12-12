-- One row per UTC hour. A recorder restart can close the same hour twice (two partial
-- rows), so the counts are summed per hour.
select
    -- DuckDB reads the "...Z" text as a timestamp with time zone; keep it as plain UTC.
    timezone('UTC', cast(hour_start as timestamptz)) as hour_start_utc,
    sum(cast(frames as bigint))::bigint as frames,
    sum(cast(lab_frames as bigint))::bigint as lab_frames,
    sum(cast(presence_frames as bigint))::bigint as presence_frames,
    sum(cast(present_frames as bigint))::bigint as present_frames,
    sum(cast(target_frames as bigint))::bigint as target_frames,
    sum(cast(skipped_frames as bigint))::bigint as skipped_frames
from {{ source('landing', 'hours') }}
group by 1
