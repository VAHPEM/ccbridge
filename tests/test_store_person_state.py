# -*- coding: utf-8 -*-
"""What a test leaves in its process: nothing that makes the next one's command a job's runner (`conftest._no_runner_left`)."""
from ccbridge import store_door_client


class TestStorePersonState:
    def test_store_person_state_1_makes_this_process_a_runner(self):
        store_door_client.as_runner("20260101-000000-x")
        assert store_door_client._runner["job"] == "20260101-000000-x"

    def test_store_person_state_2_the_next_one_is_a_command(self):
        assert store_door_client._runner == {}
