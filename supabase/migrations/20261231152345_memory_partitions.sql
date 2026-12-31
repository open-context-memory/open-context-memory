-- Defer API grants until the final guardrails migration.
CREATE TABLE "public"."memory_partitions" (
  "partition_key" text   NOT NULL,
  "revision"      bigint NOT NULL,
  "payload"       text   NOT NULL,
  CONSTRAINT "memory_partitions_pkey" PRIMARY KEY (partition_key),
  CONSTRAINT "memory_partitions_revision_check" CHECK ((revision > 0))
);

ALTER TABLE "public"."memory_partitions"
  ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE "public"."memory_partitions" FROM "anon";

CREATE POLICY "partition_insert" ON "public"."memory_partitions"
  FOR INSERT
  TO "authenticated"
  WITH CHECK (((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text))) AND (revision = 1)));

CREATE POLICY "partition_read" ON "public"."memory_partitions"
  FOR SELECT
  TO "authenticated"
  USING ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text))));

CREATE POLICY "partition_update" ON "public"."memory_partitions"
  FOR UPDATE
  TO "authenticated"
  USING ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text))))
  WITH CHECK ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text))));

REVOKE ALL ON TABLE "public"."memory_partitions" FROM "authenticated";

REVOKE ALL ON TABLE "public"."memory_partitions" FROM PUBLIC, "authenticated";

REVOKE ALL ON TABLE "public"."memory_partitions" FROM "postgres";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE "public"."memory_partitions" TO "postgres";

REVOKE ALL ON TABLE "public"."memory_partitions" FROM PUBLIC, "service_role";
