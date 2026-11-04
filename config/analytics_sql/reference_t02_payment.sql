SELECT payment_type, count(*) AS trips,
       round(100.0 * count(*) / sum(count(*)) OVER (), 6) AS pct_trips,
       round(avg(fare_amount), 6) AS avg_fare
FROM trips GROUP BY payment_type ORDER BY payment_type;
