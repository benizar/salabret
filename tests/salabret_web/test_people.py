"""Names can travel between views without becoming team assignments or review decisions."""

from pathlib import Path

from salabret_review import GeoPackageReviewRepository, ReviewService
from salabret_review.catalog import WorkspaceCatalog
from salabret_web.jobs import JobStore
from salabret_web.people import people_directory
from salabret_provenance import export_attribution


def test_directory_separates_roster_suggestions_and_project_history(tmp_path: Path) -> None:
    """Use actual reviewer registrations/receipts and see an update after the first read."""
    store = JobStore(tmp_path/'state.sqlite')
    repo = GeoPackageReviewRepository(tmp_path/'review.gpkg')
    service = ReviewService(repo)
    service.create_collection('Màscares', collection_id='masks', working_crs='EPSG:25831')
    workspaces = WorkspaceCatalog((tmp_path,))
    wid = workspaces.list_workspaces()[0].workspace_id
    catalog = {'projects':[
        {'slug':'original','team':['Núria'],'calades':[{'execution':{'operators':['Núria'],'workspace_id':wid}}]},
        {'slug':'other','team':['Biel'],'calades':[]},
    ], 'external_workspaces':[]}
    assert people_directory(catalog, workspaces, store, 'original')['participants'] == ['Núria']
    service.create_reviewer('Ada')
    repo.record_geojson_export('masks',export_attribution('Rosa'))
    store.remember_package_author('original','Pau')
    result = people_directory(catalog, workspaces, store, 'other')
    assert result == {'names':['Ada','Biel','Núria','Pau','Rosa'],'participants':[]}
    assert people_directory(catalog, workspaces, store, 'original')['participants'] == ['Ada','Núria','Pau','Rosa']
    assert catalog['projects'][0]['team'] == ['Núria']
