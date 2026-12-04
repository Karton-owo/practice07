-- Засев производственного календаря: ноябрь 2026 - январь 2027.
-- Выходные: суббота/воскресенье (EXTRACT(ISODOW) = 6,7).
-- Праздничные дни РФ (помимо выходных): в этом периоде - 4 ноября.
-- Нерабочие праздничные дни помечаются is_working_day=false + описанием.

INSERT INTO production_calendar (calendar_date, is_working_day, work_hours, description)
SELECT
    d::date AS calendar_date,
    EXTRACT(ISODOW FROM d) < 6
        AND d <> DATE '2026-11-04'            -- День народного единства
        AS is_working_day,
    8.00 AS work_hours,
    CASE
        WHEN d = DATE '2026-11-04' THEN 'праздник РФ: День народного единства'
        WHEN EXTRACT(ISODOW FROM d) >= 6 THEN 'выходной'
        ELSE NULL
    END AS description
FROM generate_series(DATE '2026-11-01', DATE '2027-01-31', INTERVAL '1 day') AS d
ON CONFLICT (calendar_date) DO NOTHING;