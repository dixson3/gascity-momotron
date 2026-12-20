"""Join reviewed, pre-work predictions to an independent operator's task observations."""


def assess(predictions, observed):
    if (not predictions.get('workflow') or not predictions.get('graph_digest')
            or any(predictions[key] != observed.get(key) for key in ('workflow', 'graph_digest'))):
        raise ValueError('observations must identify the exact frozen workflow and graph digest')
    tasks = predictions['tasks']
    if not tasks or tasks.keys() != observed['tasks'].keys():
        raise ValueError('observations must cover every frozen task key')
    outcomes = {'unassisted', 'needs-help', 'needs-replanning'}
    results = {}
    comparable = matches = 0
    for key, prediction in tasks.items():
        row = observed['tasks'][key]
        outcome = row['outcome']
        if prediction['outcome'] not in outcomes or outcome not in outcomes | {'unobserved'}:
            raise ValueError('invalid task outcome')
        if not isinstance(row.get('evidence'), str) or not row['evidence'].strip():
            raise ValueError('each observation needs an independent evidence reference or a missing-evidence explanation')
        same = outcome != 'unobserved' and row.get('initial_model') == predictions['candidate']
        match = prediction['outcome'] == outcome if same else None
        comparable += int(same)
        matches += int(match is True)
        results[key] = {'prediction': prediction['outcome'], 'observed': outcome, 'match': match,
                        'initial_model': row.get('initial_model'), 'evidence': row['evidence']}
    return {'workflow': predictions['workflow'], 'graph_digest': predictions['graph_digest'],
            'candidate': predictions['candidate'], 'tasks': results, 'matched_predictions': matches,
            'comparable_tasks': comparable, 'total_tasks': len(tasks)}
