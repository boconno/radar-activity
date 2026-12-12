-- Counts nest: present <= presence <= lab <= frames, and nothing is negative.
select hour_start_utc
from {{ ref('fct_hourly_activity') }}
where present_frames < 0
   or present_frames > presence_frames
   or presence_frames > lab_frames
   or lab_frames > frames
   or target_frames < 0
   or skipped_frames < 0
