"""A catalog entry is not a local model. Inspect only the declared artifacts and revision."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from click.testing import CliRunner

from salabret_pipeline.model_cache import verify_weights
from salabret_pipeline.model_catalog import model_manifest
from salabret_pipeline.runtime import hardware
from salabret_pipeline.weight_inventory import weight_status
from scripts.cli import cli


def test_cache_inspection_does_not_download_and_checks_pinned_bytes(tmp_path: Path) -> None:
    root = tmp_path / 'unused'
    m = {**model_manifest('solarseg'), 'weights_sha256': hashlib.sha256(b'checkpoint').hexdigest()}
    assert weight_status(root, m, verify=True)['status'] == 'missing' and not root.exists()
    repo = root / 'huggingface' / ('models--' + m['model_name'].replace('/', '--'))
    blob = repo / 'blobs' / 'fixture'; blob.parent.mkdir(parents=True); blob.write_bytes(b'checkpoint')
    for rev in ['other', m['model_revision']]:
        weight = repo / 'snapshots' / rev / 'best.pt'; weight.parent.mkdir(parents=True)
        weight.symlink_to('../../blobs/fixture')
        record = weight_status(root, m, verify=True)
        if rev == 'other': assert record['status'] == 'missing'
    assert record['bytes'] == 10 and record['sha256_verified']
    blob.write_bytes(b'corruption')
    assert weight_status(root, m, verify=True)['status'] == 'checksum_mismatch'
    with pytest.raises(ValueError, match='checksum'):
        verify_weights(weight, m['weights_sha256'])


def test_inventory_uses_all_shards_not_metadata_or_arbitrary_paths(tmp_path: Path) -> None:
    m = model_manifest('groundingdino')
    snapshot = tmp_path / 'huggingface/hub' / ('models--' + m['model_name'].replace('/', '--')) / 'snapshots' / m['model_revision']
    snapshot.mkdir(parents=True)
    index = snapshot / 'model.safetensors.index.json'
    (snapshot / 'config.json').write_text('{}')
    assert weight_status(tmp_path, m)['status'] == 'missing'
    index.write_text(json.dumps({'weight_map':{'x':'a.safetensors','y':'b.safetensors'}}))
    (snapshot / 'a.safetensors').write_bytes(b'a')
    assert weight_status(tmp_path, m)['status'] == 'partial'
    (snapshot / 'b.safetensors').write_bytes(b'b')
    result = weight_status(tmp_path, m)
    assert (result['status'],result['files'],result['bytes']) == ('present',2,2)
    index.write_text(json.dumps({'weight_map':{'x':'../../leak.safetensors'}}))
    assert weight_status(tmp_path, m)['status'] == 'partial'
    assert weight_status(tmp_path, model_manifest('sam3'))['status'] == 'planned'


def test_gpu_inventory_is_not_cuda_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(__version__='test', cuda=SimpleNamespace(is_available=lambda: False)))
    monkeypatch.setattr(hardware, '_nvidia_smi_gpus', lambda: [{'index':0,'name':'hardware only','total_vram_bytes':123}])
    report = hardware._gpu_metadata()
    assert report['gpus'] and not report['cuda_available'] and report['cuda_device_count'] == 0


@pytest.mark.parametrize(('count','status','device','expected'), [(0,'ok','cpu',1),(3,'failed','cpu',1),
                                                                   (3,'ok','cpu',1),(3,'ok','cuda',0)])
def test_explicit_cuda_mask_check_cannot_pass_on_empty_failed_or_cpu_run(
    count: int, status: str, device: str, expected: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = dict(sample_count=3,detection_count=count,consensus_count=count,mask_count=count,
                  installation_count=count,output_dir='sandbox/test',segmenter_metadata={'status':'ok'},
                  model_metadata={'fixture':{'status':status,'device':device}})
    monkeypatch.setattr('salabret_pipeline.project_test.run_repository_test', lambda *_a, **_kw: result)
    response = CliRunner().invoke(cli, ['test','run','--require-masks','--device','cuda'])
    assert response.exit_code == expected
