-- protobase:custom
-- protobase:additive
-- The index on a comment's record key that Protobase 0.157 reads the comments table with, which the comments migration
-- of an earlier version (009) did not make. `protobase migration baseline` records the table only once it is there.
create index if not exists "comments_record_key" on "comments"."comments" ("record_key");
