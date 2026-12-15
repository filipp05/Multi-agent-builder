from copy import deepcopy

import pytest

from app.brief.brief import empty_draft, prepare_review
from app.brief.model import ModelReply
from app.brief.presentation import present
from app.brief.repository import Repository
from app.brief.service import Service
from app.brief.types import UserInput
from evals.brief.run import meta, wait


def test_conflicting_budget_precedes_missing_geometry_and_has_one_question():
    draft = empty_draft()
    draft['values']['budget_minor'] = 7_000_000
    draft['conflicts']['budget_minor'] = {'previous': 7_000_000, 'candidate': 8_200_000}
    draft['ambiguities'] = [
        {'kind': 'value_conflict', 'field_path': 'budget_minor', 'message': 'Какой бюджет верный?'},
        {'kind': 'value_conflict', 'field_path': 'room.height_m', 'message': 'Какой высоты комната?'},
        {'kind': 'semantic', 'field_path': None, 'message': 'Можно шуметь утром?'},
        {'kind': 'semantic', 'field_path': None, 'message': 'Можно шуметь утром?'},
    ]
    reviewed = prepare_review(draft)
    fields = [question['field_path'] for question in reviewed['questions']]
    assert fields[0] == 'budget_minor'
    assert fields.count('budget_minor') == 1
    assert fields.count('room.height_m') == 1
    assert fields.count('clarification') == 1
    assert 'укладываются в бюджет' in reviewed['questions'][0]['message']
    assert not reviewed['ready']
    assert draft['questions'] == []


class FormOnlyModel:
    async def generate(self, request):
        return ModelReply({'candidates': [], 'ambiguities': [], 'unsupported_requests': []}, {})


@pytest.mark.asyncio
async def test_changes_survive_restart_and_refresh_reference_after_confirmation(tmp_path):
    path = tmp_path / 'project.sqlite3'
    repo = Repository(path)
    service = Service(repo, FormOnlyModel())
    initial_fields = {
        'room.length_m': '5', 'room.width_m': '4', 'room.height_m': '2.7',
        'room.openings_m2': '3', 'budget_minor': 7_000_000, 'region': 'Москва',
        'start_date': '2027-02-01', 'deadline': '2027-02-28',
    }
    try:
        state = await service.create_project(UserInput(text='Данные ремонта в форме.', fields=initial_fields), 'create')
        pid = state['project_id']
        state = await wait(repo, pid)
        state = await service.act(pid, 'confirm', meta(state))
        accepted = deepcopy(state['artifact'])
        assert present(state)['revision_changes'] == []

        async def edit(state, fields):
            await service.act(pid, 'edit', meta(state), {'input': {'text': 'Уточняю данные', 'fields': fields}})
            return await wait(repo, pid)

        state = await edit(state, {'budget_minor': 6_800_000})
        assert state['artifact'] is None
        assert state['revision'] == 2
        changes = present(Repository(path).get_project(pid))['revision_changes']
        assert [(row['field'], row['before'], row['after']) for row in changes] == [
            ('budget_minor', 7_000_000, 6_800_000)
        ]
        assert changes[0]['source'] == 'Поле формы'
        assert 'previous_confirmed_values' not in present(state)

        state = await edit(state, {'room.height_m': '2.9'})
        assert {row['field'] for row in present(state)['revision_changes']} == {'budget_minor', 'room.height_m'}
        state = await service.act(pid, 'confirm', meta(state))
        state = await edit(state, {'budget_minor': 7_100_000})
        changes = present(state)['revision_changes']
        assert [(row['field'], row['before'], row['after']) for row in changes] == [
            ('budget_minor', 6_800_000, 7_100_000)
        ]
        with repo.connect() as database:
            stored = database.execute('SELECT document FROM artifacts WHERE id=?', (accepted['artifact_id'],)).fetchone()
        assert '"budget_minor": 7000000' in stored[0]
    finally:
        await service.close()
