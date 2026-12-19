-- Allow email addresses as usernames (e.g. adeel@frosty.com).
ALTER TABLE staff DROP CONSTRAINT IF EXISTS staff_username_check;
ALTER TABLE staff ADD CONSTRAINT staff_username_check CHECK (username ~ '^[a-z0-9._@+-]{3,64}$');
