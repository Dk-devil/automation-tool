import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("extraction_model", "0006_comparisonrun_cmp_run_user_id_idx"),
    ]

    operations = [
        # ── New header fields on ComparisonRun ──────────────────────────────
        migrations.AddField(
            model_name="comparisonrun",
            name="mode",
            field=models.CharField(default="anchor_page_mapping_v2", max_length=60),
        ),
        migrations.AddField(
            model_name="comparisonrun",
            name="summary",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="comparisonrun",
            name="page_mappings",
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name="comparisonrun",
            name="unmapped_pages",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="comparisonrun",
            name="meta",
            field=models.JSONField(default=dict),
        ),
        # ── Make old blob nullable (kept for backward-compat migration) ──────
        migrations.AlterField(
            model_name="comparisonrun",
            name="comparison_data",
            field=models.JSONField(blank=True, null=True),
        ),
        # ── New ComparisonPagePair table ─────────────────────────────────────
        migrations.CreateModel(
            name="ComparisonPagePair",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("pair_index", models.PositiveIntegerField()),
                ("page_a", models.CharField(max_length=255)),
                ("page_b", models.CharField(max_length=255)),
                ("score", models.IntegerField(default=0)),
                ("confidence", models.IntegerField(default=0)),
                ("prominent_signal", models.JSONField(default=dict)),
                ("matched_anchors", models.JSONField(default=list)),
                ("kv_rows", models.JSONField(default=list)),
                ("kv_summary", models.JSONField(default=dict)),
                ("table_rows", models.JSONField(default=list)),
                ("table_summary", models.JSONField(default=dict)),
                (
                    "run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="page_pairs",
                        to="extraction_model.comparisonrun",
                    ),
                ),
            ],
            options={
                "ordering": ["pair_index"],
            },
        ),
        migrations.AddIndex(
            model_name="comparisonpagepair",
            index=models.Index(
                fields=["run", "pair_index"],
                name="cmp_pair_run_idx_idx",
            ),
        ),
    ]
