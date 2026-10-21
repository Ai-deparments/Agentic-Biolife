-- KUMUSH NUR: PostgreSQL rol, baza, kengaytma va sxema. Idempotent: qayta ishga tushirish xavfsiz.
--
-- Ishga tushiradi: deploy/kumush/install.sh — postgres foydalanuvchisi sifatida, lokal socket orqali (peer auth).
-- Parol bu faylda YO'Q: install.sh psql o'zgaruvchisini stdin orqali beradi (buyruq qatorida, "ps" da ko'rinmaydi):
--     \set kumush_parol '<PAROL>'          <- .env dagi DATABASE_URL paroli (bo'sh bo'lsa install.sh yaratadi)
--     \i .../deploy/kumush/postgres_setup.sql
-- Qo'lda (faqat favqulodda; parol bir lahza "ps" da ko'rinadi):
--     sudo -u postgres psql -X -v ON_ERROR_STOP=1 -v kumush_parol='<PAROL>' -f deploy/kumush/postgres_setup.sql
--
-- Natija: rol kumush_app (superuser EMAS, faqat LOGIN), baza kumush_nur (egasi kumush_app, boshqa rollar ulana
-- olmaydi), pg_trgm kengaytmasi, sxema sql/001_katalog.sql (W3) bir marta, kumush_app nomidan (jadvallar egasi u).
-- Faqat lokal ulanish: DATABASE_URL 127.0.0.1 ga; listen_addresses ni install.sh tekshiradi (bu fayl pg_hba.conf va
-- postgresql.conf ga tegmaydi — server boshqa ilovalar bilan umumiy bo'lishi mumkin).

\set ON_ERROR_STOP on
\set QUIET on
\if :{?kumush_parol}
\else
  \echo 'XATO: kumush_parol berilmagan — deploy/kumush/install.sh orqali ishga tushiring'
  DO $$ BEGIN RAISE EXCEPTION 'kumush_parol berilmagan'; END $$;
\endif

-- parolli buyruqlar server logiga tushmasin (xato bo'lsa ham)
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET client_min_messages = warning;
-- parol hash'i har doim SCRAM (PostgreSQL 13 va eskisida standart md5 edi); pg_hba.conf dagi 127.0.0.1 qatori ham
-- scram-sha-256 bo'lsin (install.sh ulanish xatosida eslatadi)
SET password_encryption = 'scram-sha-256';

-- 1) Rol: superuser emas, baza/rol yarata olmaydi, replikatsiya va RLS'ni chetlab o'ta olmaydi
SELECT format('CREATE ROLE kumush_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
              'NOINHERIT CONNECTION LIMIT 20 PASSWORD %L', :'kumush_parol')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kumush_app') \gexec
-- har ishga tushirishda atributlar va parol .env dagi bilan bir xil bo'lsin (kimdir qo'lda o'zgartirgan bo'lsa ham)
SELECT format('ALTER ROLE kumush_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
              'NOINHERIT CONNECTION LIMIT 20 PASSWORD %L', :'kumush_parol') \gexec
\unset kumush_parol

-- 2) Baza: egasi kumush_app; PUBLIC (Sun, Adamari va boshqa rollar) ulana olmaydi
SELECT 'CREATE DATABASE kumush_nur OWNER kumush_app ENCODING ''UTF8'' TEMPLATE template0'
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kumush_nur') \gexec
ALTER DATABASE kumush_nur OWNER TO kumush_app;
REVOKE ALL ON DATABASE kumush_nur FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE kumush_nur TO kumush_app;

\connect kumush_nur
\set QUIET on
SET client_min_messages = warning;

-- 3) Kengaytma (superuser sifatida): pg_trgm — xato yozilgan so'zni topish (admin/dashboard qidiruvi)
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 4) public sxema faqat kumush_app niki (PG 14 da PUBLIC hamma yerda jadval yarata olardi)
ALTER SCHEMA public OWNER TO kumush_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- 5) Sxema: sql/001_katalog.sql (W3) — kumush_app nomidan (jadvallar egasi u), bitta tranzaksiyada (xato bo'lsa
--    hammasi qaytariladi). Qo'llanganmi — W3 ning schema_migrations jadvali (oxsync/db.py ham shuni tekshiradi)
SET ROLE kumush_app;
SELECT to_regclass('public.schema_migrations') IS NOT NULL AS bor_jadval \gset
\if :bor_jadval
  SELECT NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = '001_katalog') AS kerak_001 \gset
\else
  \set kerak_001 true
\endif
\if :kerak_001
  \echo '  sxema: sql/001_katalog.sql qo''llanmoqda'
  BEGIN;
  \ir ../../sql/001_katalog.sql
  INSERT INTO schema_migrations (version) VALUES ('001_katalog') ON CONFLICT (version) DO NOTHING;
  COMMIT;
\else
  \echo '  sxema: 001_katalog allaqachon qo''llangan'
\endif
RESET ROLE;

-- 6) Tekshiruv: rol superuser emas, PUBLIC bazaga ulana olmaydi
SELECT rolsuper AS kumush_superuser FROM pg_roles WHERE rolname = 'kumush_app' \gset
\if :kumush_superuser
  DO $$ BEGIN RAISE EXCEPTION 'kumush_app superuser bo''lib qolgan'; END $$;
\endif
\echo '  PostgreSQL: kumush_app (NOSUPERUSER), kumush_nur, pg_trgm — tayyor'
