SELECT CAST(hour(pickup_time) AS INTEGER) AS hour, count(*) AS trips
FROM trips GROUP BY 1 ORDER BY trips DESC, hour ASC LIMIT 1;
