"""Real MQTT-to-companion migration, including recorder and saved consumers."""
from datetime import datetime, timedelta, timezone
import json
import secrets
import tempfile
import time
import unittest
from pathlib import Path

import paho.mqtt.publish as publish

from test_integration import (CompanionServer, URL, add_agent, registered, same_state, session,
                              snapshot, state, wait_for, wait_state, ws)


class MigrationTests(unittest.TestCase):
    def test_mqtt_identity_names_metadata_history_and_consumers(self):
        client = session()
        flow = client.post(URL + '/api/config/config_entries/flow', json={
            'handler': 'mqtt', 'show_advanced_options': True}, timeout=20).json()
        if flow['type'] == 'menu':
            flow = client.post(URL + '/api/config/config_entries/flow/' + flow['flow_id'],
                               json={'next_step_id': 'broker'}, timeout=20).json()
        self.assertEqual(flow['type'], 'form', flow)
        broker_input = {'broker': 'migration-broker', 'port': 1883, 'username': '', 'password': ''}
        if any(field['name'] == 'other_settings' for field in flow['data_schema']):
            broker_input['other_settings'] = {'set_client_cert': False, 'set_ca_cert': 'off', 'transport': 'tcp'}
        result = client.post(URL + '/api/config/config_entries/flow/' + flow['flow_id'],
                             json=broker_input, timeout=30).json()
        self.assertEqual(result.get('type'), 'create_entry', {'result': result, 'form': flow})
        wait_for(lambda: client.get(URL + '/api/config/config_entries/entry', timeout=10).json(),
                 lambda rows: any(e['domain'] == 'mqtt' and e['state'] == 'loaded' for e in rows), 'MQTT loaded')
        mac = '02:11:22:33:44:55'
        device = {'identifiers': ['old-host'], 'connections': [['mac', mac]],
                  'name': 'Legacy Box', 'model': 'RPi MQTT Monitor 1.0', 'manufacturer': 'github.com/hjelev'}
        def send(topic, payload):
            publish.single(topic, json.dumps(payload) if isinstance(payload, dict) else str(payload),
                           hostname='migration-broker', retain=True)
        for key, name, unit, cls in [('cpu_load', 'CPU load', '%', None),
                                      ('cpu_temp', 'CPU Temperature', '°C', 'temperature')]:
            config = {'name': name, 'unique_id': 'old-host_' + key, 'state_topic': 'test/' + key,
                      'unit_of_measurement': unit, 'state_class': 'measurement', 'device': device}
            if cls:
                config['device_class'] = cls
            send('homeassistant/sensor/migration_' + key + '/config', config)
            send('test/' + key, 21 if key == 'cpu_load' else 41)
        send('homeassistant/binary_sensor/migration_update/config', {
            'name': 'RPi MQTT Monitor', 'unique_id': 'old-host_git_update', 'state_topic': 'test/update',
            'device_class': 'update', 'device': device})
        send('test/update', 'OFF')
        mqtt_entities = wait_for(lambda: ws({'type': 'config/entity_registry/list'}),
            lambda rows: len([e for e in rows if e['unique_id'].startswith('old-host_')]) == 3, 'MQTT discovery')
        old = {e['unique_id'].removeprefix('old-host_'): e for e in mqtt_entities
               if e['unique_id'].startswith('old-host_')}
        chosen = 'sensor.my_original_cpu'
        ws({'type': 'config/entity_registry/update', 'entity_id': old['cpu_load']['entity_id'],
            'new_entity_id': chosen, 'name': 'My CPU', 'icon': 'mdi:chip', 'hidden_by': 'user'})
        ws({'type': 'config/device_registry/update', 'device_id': old['cpu_load']['device_id'],
            'name_by_user': 'My original host'})
        # A user-disabled sensor must stay disabled after changing platform.
        ws({'type': 'config/entity_registry/update', 'entity_id': old['cpu_temp']['entity_id'],
            'disabled_by': 'user'})
        before = {e['unique_id'].removeprefix('old-host_'): e for e in ws({'type': 'config/entity_registry/list'})
                  if e['unique_id'].startswith('old-host_')}
        wait_state(client, chosen, '21')
        before_name = state(client, chosen)['attributes']['friendly_name']
        update_id = before['git_update']['entity_id']
        update_name = state(client, update_id)['attributes']['friendly_name']
        start = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(minute=0, second=0, microsecond=0).isoformat()
        ws({'type': 'recorder/import_statistics', 'metadata': {'statistic_id': chosen,
            'source': 'recorder', 'name': None, 'has_sum': False, 'mean_type': 1,
            'unit_class': 'unitless', 'unit_of_measurement': '%'},
            'stats': [{'start': start, 'mean': 21.0, 'min': 20.0, 'max': 22.0}]})
        stats_query = {'type': 'recorder/statistics_during_period', 'start_time': start,
                       'statistic_ids': [chosen], 'period': 'hour', 'types': ['mean', 'min', 'max']}
        original_statistics = wait_for(lambda: ws(stats_query), lambda rows: bool(rows.get(chosen)),
                                       'recorder import committed')
        dashboard = {'views': [{'title': 'Migration', 'cards': [{'type': 'entities',
                          'entities': [chosen, update_id]}]}]}
        ws({'type': 'lovelace/config/save', 'config': dashboard})
        automation = {'alias': 'Migration consumer', 'triggers': [{'trigger': 'numeric_state',
            'entity_id': chosen, 'above': 70}], 'actions': [{'action': 'input_boolean.turn_on',
            'target': {'entity_id': 'input_boolean.migration_seen'}}], 'mode': 'single'}
        response = client.post(URL + '/api/config/automation/config/migration_consumer', json=automation, timeout=20)
        self.assertEqual(response.status_code, 200, response.text)
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer('Entirely different API name', '127.0.0.1', Path(directory) / 'pair.json',
                                    port=0, mqtt_identity={'hostname': 'old-host', 'mac': mac})
            agent.update_snapshot(snapshot(60))
            agent.configure({'git_update': True, 'monitor_update': {'installed_ver': '1', 'new_ver': '2'}}, {})
            agent.start(advertise=False)
            entry = None
            try:
                entry = add_agent(client, agent)
                rows = wait_for(lambda: registered(entry, True), lambda rows: len(rows) == 4, 'adopted entities')
                current = {e['unique_id'].split(':', 1)[1]: e for e in rows}
                for key, previous in before.items():
                    actual = current[key]
                    for field in ('entity_id', 'id', 'name', 'icon', 'disabled_by', 'hidden_by', 'labels', 'area_id'):
                        self.assertEqual(actual.get(field), previous.get(field), (key, field))
                self.assertEqual(wait_state(client, chosen, '60')['attributes']['friendly_name'], before_name)
                self.assertEqual(wait_state(client, update_id, 'on')['attributes']['friendly_name'], update_name)
                self.assertEqual(ws(stats_query), original_statistics)
                self.assertEqual(ws({'type': 'lovelace/config'}), dashboard)
                agent.update_snapshot(snapshot(75))
                wait_state(client, chosen, '75')
                wait_state(client, 'input_boolean.migration_seen', 'on')
                wait_for(lambda: {row['state'] for group in client.get(URL + '/api/history/period',
                    params={'filter_entity_id': chosen}, timeout=20).json() for row in group},
                    lambda values: all(any(same_state(value, expected) for value in values)
                                       for expected in ('21', '60', '75')),
                    'original and companion history committed')
                response = client.post(URL + '/api/config/config_entries/entry/' + entry + '/reload', timeout=30)
                self.assertEqual(response.status_code, 200)
                wait_state(client, chosen, '75')
                self.assertEqual(ws(stats_query), original_statistics)
                self.assertFalse(any(e['platform'] == 'mqtt' and e['entity_id'] == chosen
                                     for e in ws({'type': 'config/entity_registry/list'})))
            finally:
                if entry:
                    client.delete(URL + '/api/config/config_entries/entry/' + entry, timeout=20)
                agent.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
