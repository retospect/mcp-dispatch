-- What docs/services.md marks "tried" and "measured", as it was run on 29 Nov 2026
-- (Postgres 17.12, image pgvector/pgvector:pg17, a laptop). To run it again:
--
--   c=$(docker run -d --rm -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:pg17)
--   sleep 5; docker exec -i $c psql -U postgres -q -At < docs/services-tried.sql; docker rm -f $c
--
-- Errors are part of it: each one is announced by the line before it. About two minutes.

\echo '##### A. a schema and a role for each module (part 2)'
CREATE EXTENSION vector;
CREATE ROLE mod_shelf NOLOGIN; CREATE ROLE mod_other NOLOGIN;
CREATE ROLE app LOGIN; GRANT mod_shelf, mod_other TO app;
CREATE SCHEMA shelf AUTHORIZATION mod_shelf;
CREATE SCHEMA other AUTHORIZATION mod_other;
CREATE TABLE shelf.item (id int PRIMARY KEY, t text); ALTER TABLE shelf.item OWNER TO mod_shelf;
CREATE TABLE other.item (id int PRIMARY KEY, shelf_id int REFERENCES shelf.item(id)); ALTER TABLE other.item OWNER TO mod_other;
INSERT INTO shelf.item VALUES (1,'a'); INSERT INTO other.item VALUES (7,1);
SET SESSION AUTHORIZATION app;
\echo 'A1 expect a row: a module reads its own table by a bare name'
BEGIN; SET LOCAL ROLE mod_shelf; SET LOCAL search_path = shelf; SELECT * FROM item; ROLLBACK;
\echo 'A2 expect "permission denied for schema other": a module reads the other one'
BEGIN; SET LOCAL ROLE mod_shelf; SELECT * FROM other.item; ROLLBACK;
\echo 'A3 expect "permission denied for schema other": a module makes a table in the other one'
BEGIN; SET LOCAL ROLE mod_shelf; CREATE TABLE other.sneak (x int); ROLLBACK;
\echo 'A4 expect app|app and a row: the same session takes the role off again'
BEGIN; SET LOCAL ROLE mod_shelf; RESET ROLE; SELECT current_user, session_user; SET LOCAL ROLE mod_other; SELECT * FROM other.item; ROLLBACK;
\echo 'A5 expect t|0: a table made and a column added in a transaction that rolled back are gone'
BEGIN; SET LOCAL ROLE mod_shelf; CREATE TABLE shelf.t2 (x int); ALTER TABLE shelf.item ADD COLUMN extra text; ROLLBACK;
SELECT to_regclass('shelf.t2') IS NULL, count(*) FILTER (WHERE column_name='extra') FROM information_schema.columns WHERE table_schema='shelf';
\echo 'A6 expect: type "vector" does not exist, then [1,2]'
BEGIN; SET LOCAL search_path = shelf; SELECT '[1,2]'::vector; ROLLBACK;
BEGIN; SET LOCAL search_path = shelf, public; SELECT '[1,2]'::vector; ROLLBACK;
RESET SESSION AUTHORIZATION;
\echo 'A7 expect the foreign key of the other module gone and its row kept (item_pkey; 7|1)'
DROP SCHEMA shelf CASCADE;
SELECT conname FROM pg_constraint WHERE conrelid = 'other.item'::regclass; SELECT * FROM other.item;
\echo 'A8 expect: a name with a hyphen is taken when quoted; "pg_" is refused'
CREATE SCHEMA "my-plugin"; CREATE SCHEMA pg_mine;
DROP SCHEMA other CASCADE; DROP SCHEMA "my-plugin";

\echo '##### B. what the database holds for things and links (part 4)'
CREATE SCHEMA things;
CREATE TABLE things.thing (id bigserial PRIMARY KEY, address text UNIQUE NOT NULL, title text NOT NULL);
CREATE TABLE things.link (src bigint NOT NULL REFERENCES things.thing(id) ON DELETE CASCADE, rel text NOT NULL,
                          dst bigint NOT NULL REFERENCES things.thing(id) ON DELETE RESTRICT, PRIMARY KEY (src, rel, dst));
CREATE INDEX link_dst ON things.link (dst);
GRANT USAGE ON SCHEMA things TO mod_shelf, mod_other;
GRANT SELECT, INSERT, DELETE, REFERENCES ON things.thing TO mod_shelf, mod_other;
CREATE SCHEMA shelf AUTHORIZATION mod_shelf; CREATE SCHEMA lab AUTHORIZATION mod_other;
SET ROLE mod_shelf;
CREATE TABLE shelf.book (thing_id bigint PRIMARY KEY REFERENCES things.thing(id) ON DELETE CASCADE, isbn text);
RESET ROLE; SET ROLE mod_other;
CREATE TABLE lab.sample (thing_id bigint PRIMARY KEY REFERENCES things.thing(id) ON DELETE CASCADE, mass real);
RESET ROLE;
WITH t AS (INSERT INTO things.thing(address,title) VALUES ('shelf/book/b1','Dune') RETURNING id) INSERT INTO shelf.book SELECT id,'978' FROM t;
WITH t AS (INSERT INTO things.thing(address,title) VALUES ('lab/sample/s1','Sand') RETURNING id) INSERT INTO lab.sample SELECT id,1.5 FROM t;
INSERT INTO things.link VALUES (2,'cites',1);
\echo 'B1 expect refused: a link to a thing that is not there'
INSERT INTO things.link VALUES (2,'cites',99);
\echo 'B2 expect refused: a module row without a stub'
INSERT INTO shelf.book VALUES (99,'x');
\echo 'B3 expect refused: deleting a thing that something links to'
DELETE FROM things.thing WHERE address='shelf/book/b1';
\echo 'B4 expect 0|0: deleting the linking thing takes its module row and its link'
DELETE FROM things.thing WHERE address='lab/sample/s1';
SELECT (SELECT count(*) FROM lab.sample), (SELECT count(*) FROM things.link);
\echo 'B5 expect shelf/book/b1: dropping a module schema leaves its stub'
DROP SCHEMA shelf CASCADE; SELECT address FROM things.thing;
\echo 'B6 expect an id: a stub with no module row can be made'
INSERT INTO things.thing(address,title) VALUES ('lab/sample/ghost','no row') RETURNING id;
DROP SCHEMA things CASCADE; DROP SCHEMA lab CASCADE;

\echo '##### C. times with 1,000,000 things and 3,000,000 links (part 4)'
CREATE SCHEMA things; CREATE SCHEMA shelf; CREATE SCHEMA plain;
CREATE TABLE things.thing (id bigserial PRIMARY KEY, address text UNIQUE NOT NULL, title text NOT NULL);
CREATE TABLE things.link (src bigint NOT NULL REFERENCES things.thing(id) ON DELETE CASCADE, rel text NOT NULL,
                          dst bigint NOT NULL REFERENCES things.thing(id) ON DELETE RESTRICT, PRIMARY KEY (src, rel, dst));
CREATE INDEX link_dst ON things.link (dst);
CREATE TABLE shelf.book (thing_id bigint PRIMARY KEY REFERENCES things.thing(id) ON DELETE CASCADE, isbn text);
CREATE TABLE plain.book (thing_id bigint PRIMARY KEY, isbn text);
CREATE TABLE plain.link (src bigint NOT NULL, rel text NOT NULL, dst bigint NOT NULL, PRIMARY KEY (src, rel, dst));
CREATE INDEX plink_dst ON plain.link (dst);
\timing on
\echo 'C1 1,000,000 things (was 4.0 s)'
INSERT INTO things.thing(address,title) SELECT 'shelf/book/b'||i, 'title '||i FROM generate_series(1,1000000) i;
\echo 'C2 1,000,000 module rows with the foreign key (2.6 s), then without (0.7 s)'
INSERT INTO shelf.book SELECT i, 'isbn'||i FROM generate_series(1,1000000) i;
INSERT INTO plain.book SELECT i, 'isbn'||i FROM generate_series(1,1000000) i;
\echo 'C3 3,000,000 links with both foreign keys (20.1 s), then without (6.4 s)'
INSERT INTO things.link SELECT i%1000000+1, 'r'||(i%3), (i*7919::bigint + (i/1000000)*104729)%1000000+1 FROM generate_series(1,3000000) i;
INSERT INTO plain.link SELECT i%1000000+1, 'r'||(i%3), (i*7919::bigint + (i/1000000)*104729)%1000000+1 FROM generate_series(1,3000000) i;
\timing off
ANALYZE;
\timing on
\echo 'C4 1,000 links written one after another (10 ms)'
DO $$ BEGIN FOR i IN 1..1000 LOOP INSERT INTO things.link VALUES (i, 'x', 1000001 - i); END LOOP; END $$;
\echo 'C5 the links of one thing, out and in, with titles (0.9 ms)'
SELECT count(*) FROM (SELECT t.title FROM things.link l JOIN things.thing t ON t.id=l.dst WHERE l.src=424242
                      UNION ALL SELECT t.title FROM things.link l JOIN things.thing t ON t.id=l.src WHERE l.dst=424242) x;
\echo 'C6 everything within two hops of one thing (0.6 ms)'
WITH h1 AS (SELECT dst AS id FROM things.link WHERE src=424242 UNION SELECT src FROM things.link WHERE dst=424242),
     h2 AS (SELECT l.dst AS id FROM things.link l JOIN h1 ON l.src=h1.id UNION SELECT l.src FROM things.link l JOIN h1 ON l.dst=h1.id)
SELECT count(*) FROM (SELECT id FROM h1 UNION SELECT id FROM h2) x;
\echo 'C7 a thing by its address, with its module row (0.3 ms)'
SELECT b.isbn FROM things.thing t JOIN shelf.book b ON b.thing_id=t.id WHERE t.address='shelf/book/b777777';
\timing off
INSERT INTO things.thing(id,address,title) VALUES (2000001,'shelf/book/new','n'); INSERT INTO shelf.book VALUES (2000001,'n');
INSERT INTO things.link VALUES (2000001,'a',1),(2000001,'b',2),(2000001,'c',3);
\timing on
\echo 'C8 deleting one thing with its module row and three links (1.2 ms)'
DELETE FROM things.thing WHERE id=2000001;
\timing off
DROP INDEX things.link_dst;
INSERT INTO things.thing(id,address,title) VALUES (2000002,'shelf/book/new2','n'); INSERT INTO shelf.book VALUES (2000002,'n');
INSERT INTO things.link VALUES (2000002,'a',1),(2000002,'b',2),(2000002,'c',3);
\timing on
\echo 'C9 the same with the index on the target of a link missing (79 ms)'
DELETE FROM things.thing WHERE id=2000002;
\timing off
CREATE INDEX link_dst ON things.link (dst);

\echo '##### D. deleting things that link to each other (part 4)'
\echo 'D1 expect refused: 100,000 things in one statement, links from outside already gone'
BEGIN;
DELETE FROM things.link WHERE dst BETWEEN 1 AND 100000 AND src > 100000;
DELETE FROM things.thing WHERE id BETWEEN 1 AND 100000;
ROLLBACK;
\timing on
\echo 'D2 works: every link of the set first, then the things (0.3 s and 1.3 s)'
BEGIN;
DELETE FROM things.link WHERE dst BETWEEN 1 AND 100000 OR src BETWEEN 1 AND 100000;
DELETE FROM things.thing WHERE id BETWEEN 1 AND 100000;
COMMIT;
\timing off
ALTER TABLE things.link DROP CONSTRAINT link_dst_fkey;
ALTER TABLE things.link ADD CONSTRAINT link_dst_fkey FOREIGN KEY (dst) REFERENCES things.thing(id) DEFERRABLE INITIALLY IMMEDIATE;
\timing on
\echo 'D3 works: the check put off to the commit (0.2 s, 0.5 s, and 0.7 s for the commit)'
BEGIN; SET CONSTRAINTS ALL DEFERRED;
DELETE FROM things.link WHERE dst BETWEEN 200001 AND 300000 AND src NOT BETWEEN 200001 AND 300000;
DELETE FROM things.thing WHERE id BETWEEN 200001 AND 300000;
COMMIT;
\timing off
\echo 'D4 expect refused at the commit: the same with a link from outside left in place'
BEGIN; SET CONSTRAINTS ALL DEFERRED; DELETE FROM things.thing WHERE id BETWEEN 300001 AND 300010; COMMIT;
SELECT (SELECT count(*) FROM things.thing) AS things, (SELECT count(*) FROM shelf.book) AS books;
