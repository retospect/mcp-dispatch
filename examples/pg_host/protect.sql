-- Only the migration role assigns publishers. A generic content edit has
-- neither the role nor the transaction-local publication scope.
CREATE UNIQUE INDEX IF NOT EXISTS package_file_name
    ON core.record ((data->>'scope'), title COLLATE "C")
    WHERE type = 'package-file';

CREATE OR REPLACE FUNCTION core.guard_package_file() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    scope text := current_setting('package_files.scope', true);
    wanted text;
BEGIN
    IF TG_TABLE_NAME = 'record' THEN
        IF TG_OP <> 'DELETE' AND EXISTS (
            SELECT FROM core.record WHERE type = 'package-file'
              AND id IN (NEW.root, NEW.parent)
        ) THEN
            RAISE insufficient_privilege USING MESSAGE = 'Package files cannot own child records';
        END IF;
        IF OLD.type = 'package-file' THEN
            wanted := OLD.data->>'scope';
            IF TG_OP = 'DELETE' OR NEW.type <> OLD.type
               OR NEW.title IS DISTINCT FROM OLD.title
               OR NEW.data->>'scope' IS DISTINCT FROM wanted THEN
                RAISE insufficient_privilege USING MESSAGE = 'Keep the package file identity';
            END IF;
        ELSIF NEW.type = 'package-file' THEN
            IF TG_OP <> 'INSERT' THEN
                RAISE insufficient_privilege USING MESSAGE = 'Cannot convert a package file';
            END IF;
            wanted := NEW.data->>'scope';
        ELSE
            RETURN COALESCE(NEW, OLD);
        END IF;
    ELSIF TG_ARGV[0] = 'vectors' THEN
        IF OLD.type IS DISTINCT FROM 'package-file' AND NEW.type IS DISTINCT FROM 'package-file' THEN
            RETURN COALESCE(NEW, OLD);
        END IF;
        SELECT data->>'scope' INTO wanted FROM core.record
         WHERE id = COALESCE(OLD.record, NEW.record) AND type = 'package-file';
        IF TG_OP <> 'DELETE' AND NOT EXISTS (
            SELECT FROM core.state WHERE record IS NULL
              AND key = 'package-file-acl.' || wanted AND value->>'model' = NEW.embedder
        ) THEN
            RAISE insufficient_privilege USING MESSAGE = 'Check the active model and segmenter';
        END IF;
    ELSE
        IF OLD.key LIKE 'package-file-acl.%' OR NEW.key LIKE 'package-file-acl.%' THEN
            IF current_user <> TG_ARGV[0] THEN
                RAISE insufficient_privilege USING MESSAGE = 'Only migrations assign publishers';
            END IF;
            RETURN COALESCE(NEW, OLD);
        ELSIF OLD.key LIKE 'package-file.%' OR NEW.key LIKE 'package-file.%' THEN
            wanted := COALESCE(OLD.key, NEW.key);
            IF TG_OP = 'DELETE' OR NEW.key <> wanted THEN
                RAISE insufficient_privilege USING MESSAGE = 'Keep the accepted generation';
            END IF;
        ELSE
            RETURN COALESCE(NEW, OLD);
        END IF;
    END IF;
    IF wanted IS NULL OR scope IS DISTINCT FROM wanted OR NOT EXISTS (
        SELECT FROM core.state WHERE record IS NULL
          AND key = 'package-file-acl.' || wanted AND value->>'role' = current_user
    ) THEN
        RAISE insufficient_privilege USING MESSAGE = 'Package files are read-only';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;

CREATE OR REPLACE TRIGGER protect_package_files
BEFORE INSERT OR UPDATE OR DELETE ON core.record
FOR EACH ROW EXECUTE FUNCTION core.guard_package_file();

CREATE OR REPLACE TRIGGER protect_package_vectors
BEFORE INSERT OR UPDATE OR DELETE ON core.embedding
FOR EACH ROW EXECUTE FUNCTION core.guard_package_file('vectors');

DO $$
BEGIN
    EXECUTE format('CREATE OR REPLACE TRIGGER protect_package_state
        BEFORE INSERT OR UPDATE OR DELETE ON core.state
        FOR EACH ROW EXECUTE FUNCTION core.guard_package_file(%L)', current_user);
END $$;
