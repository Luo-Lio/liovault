from collector import download_index, pipeline


def test_pipeline_reexports_download_index_implementations():
    assert pipeline.IndexMissing is download_index.IndexMissing
    assert pipeline._DOWNLOAD_INDEX_LOCK is download_index._DOWNLOAD_INDEX_LOCK
    assert pipeline._read_download_index is download_index.read_download_index
    assert pipeline._bundle_ref_map is download_index.bundle_ref_map
    assert pipeline._latest_download_index is download_index.latest_download_index
    assert pipeline._write_back_bundle_refs is download_index.write_back_bundle_refs
    assert pipeline.merge_bundle_measurements is download_index.merge_bundle_measurements
    assert pipeline.merge_index_measurements is download_index.merge_index_measurements
