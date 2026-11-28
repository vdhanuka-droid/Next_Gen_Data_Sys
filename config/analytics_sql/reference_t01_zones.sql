SELECT z.location_id, z.zone, count(*) AS trips,
       round(avg(t.distance_miles), 6) AS avg_distance,
       round(avg(t.fare_amount), 6) AS avg_fare
FROM trips t JOIN zones z ON t.pickup_zone_id = z.location_id
GROUP BY z.location_id, z.zone
ORDER BY trips DESC, z.location_id ASC LIMIT 5;
