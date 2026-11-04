WITH counts AS (
 SELECT CASE WHEN isodow(pickup_time) IN (6,7) THEN 'weekend' ELSE 'weekday' END AS day_type,
        count(*) AS trips, avg(distance_miles) AS avg_distance, avg(fare_amount) AS avg_fare
 FROM trips GROUP BY 1
), days AS (
 SELECT day_type, count(*) AS n_days FROM calendar GROUP BY 1
)
SELECT c.day_type, c.trips,
       round(c.trips * 1.0 / d.n_days, 6) AS avg_daily_trips,
       round(c.avg_distance, 6) AS avg_distance,
       round(c.avg_fare, 6) AS avg_fare
FROM counts c JOIN days d USING (day_type)
ORDER BY c.day_type;
