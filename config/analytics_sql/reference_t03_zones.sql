WITH peak AS (
 SELECT CAST(hour(pickup_time) AS INTEGER) AS pickup_hour, count(*) AS trips
 FROM trips GROUP BY 1 ORDER BY trips DESC, pickup_hour ASC LIMIT 1
)
SELECT z.location_id, z.zone, count(*) AS trips,
       round(avg(t.fare_amount), 6) AS avg_fare
FROM trips t JOIN zones z ON t.pickup_zone_id = z.location_id
WHERE hour(t.pickup_time) = (SELECT pickup_hour FROM peak)
GROUP BY z.location_id, z.zone
ORDER BY trips DESC, z.location_id ASC LIMIT 5;
