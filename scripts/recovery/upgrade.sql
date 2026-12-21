SELECT version();
SELECT name, installed_version, default_version FROM pg_available_extensions
WHERE installed_version IS NOT NULL ORDER BY name;
