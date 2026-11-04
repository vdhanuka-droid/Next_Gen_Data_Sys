SET threads = 2;
SET memory_limit = '2GiB';

CREATE TABLE zones AS
SELECT CAST(LocationID AS INTEGER) AS location_id,
       CAST(Borough AS VARCHAR) AS borough,
       CAST(Zone AS VARCHAR) AS zone
FROM read_csv_auto('external/analytics/taxi_q1_2024/raw/taxi_zone_lookup.csv');

CREATE TABLE trips AS
SELECT
    CAST(tpep_pickup_datetime AS TIMESTAMP) AS pickup_time,
    CAST(tpep_dropoff_datetime AS TIMESTAMP) AS dropoff_time,
    CAST(PULocationID AS INTEGER) AS pickup_zone_id,
    CAST(DOLocationID AS INTEGER) AS dropoff_zone_id,
    CAST(trip_distance AS DOUBLE) AS distance_miles,
    CAST(fare_amount AS DOUBLE) AS fare_amount,
    CAST(total_amount AS DOUBLE) AS total_amount,
    CAST(payment_type AS INTEGER) AS payment_type
FROM read_parquet([
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-01.parquet',
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-02.parquet',
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-03.parquet'
], union_by_name = true)
WHERE tpep_pickup_datetime >= TIMESTAMP '2024-01-01'
  AND tpep_pickup_datetime <  TIMESTAMP '2024-04-01'
  AND tpep_dropoff_datetime > tpep_pickup_datetime
  AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) <= 14400
  AND trip_distance > 0 AND trip_distance <= 100
  AND fare_amount > 0 AND fare_amount <= 500
  AND total_amount > 0 AND total_amount <= 1000
  AND payment_type IN (1, 2)
  AND PULocationID BETWEEN 1 AND 263
  AND DOLocationID BETWEEN 1 AND 263;

CREATE TABLE calendar AS
SELECT CAST(d AS DATE) AS trip_date,
       CASE WHEN isodow(d) IN (6, 7) THEN 'weekend' ELSE 'weekday' END AS day_type
FROM generate_series(DATE '2024-01-01', DATE '2024-03-31', INTERVAL 1 DAY) AS g(d);
CHECKPOINT;
