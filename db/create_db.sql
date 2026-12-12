-- Запускается один раз от суперпользователя postgres:
--   sudo -u postgres psql < db/create_db.sql
-- Пароль простой только потому, что это локальная учебная база.
CREATE ROLE stripe_app WITH LOGIN PASSWORD 'stripe_pass';
CREATE DATABASE stripe_shop OWNER stripe_app;
