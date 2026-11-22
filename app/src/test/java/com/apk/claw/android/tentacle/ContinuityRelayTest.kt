package com.apk.claw.android.tentacle

import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ContinuityRelayTest {

    @Test
    fun parsesFullSnapshotIncludingApprovalsStallsHandoffsAndTasks() {
        val raw = """
            {
              "schema": "echo.continuity.v1",
              "pending_approvals": [
                {
                  "item_id": "approval:apr_99",
                  "kind": "approval_request",
                  "run_id": "run-mobile-sync",
                  "title": "Deploy App Package",
                  "phase": "awaiting_approval",
                  "summary": "Allow app.storage permission",
                  "status": "pending",
                  "source_device": "desktop",
                  "target_devices": ["pixel-9"],
                  "risk_level": "high",
                  "approval_id": "apr_99"
                }
              ],
              "active_tasks": [
                {
                  "item_id": "progress:run-1",
                  "kind": "task_progress",
                  "run_id": "run-1",
                  "title": "Build Echo Suite",
                  "phase": "verifying",
                  "status": "running"
                }
              ],
              "stall_alerts": [
                {
                  "item_id": "stall:run-2",
                  "kind": "stall_alert",
                  "run_id": "run-2",
                  "title": "Long Research",
                  "summary": "Waiting for approval",
                  "status": "stalled",
                  "stalled_seconds": 180.5
                }
              ],
              "handoffs": [
                {
                  "item_id": "handoff:h_1",
                  "kind": "handoff",
                  "run_id": "run-3",
                  "title": "Review on Phone",
                  "target_devices": ["pixel-9"],
                  "route": "/device-tasks",
                  "status": "handoff_ready"
                }
              ]
            }
        """.trimIndent()

        val obj = JsonParser.parseString(raw).asJsonObject
        val snap = ContinuityRelay.parseSnapshot(obj)

        assertEquals("echo.continuity.v1", snap.schema)
        assertTrue(snap.hasActionableItems)
        assertEquals(1, snap.pendingApprovals.size)
        assertEquals("apr_99", snap.pendingApprovals[0].approvalId)
        assertEquals("high", snap.pendingApprovals[0].riskLevel)
        assertEquals(listOf("pixel-9"), snap.pendingApprovals[0].targetDevices)
        assertEquals(1, snap.activeTasks.size)
        assertEquals("verifying", snap.activeTasks[0].phase)
        assertEquals(1, snap.stallAlerts.size)
        assertEquals(180.5, snap.stallAlerts[0].stalledSeconds, 0.01)
        assertEquals(1, snap.handoffs.size)
        assertEquals("/device-tasks", snap.handoffs[0].route)
    }

    @Test
    fun handlesNullAndEmptySnapshotsSafely() {
        assertFalse(ContinuityRelay.parseSnapshot(null).hasActionableItems)
        val empty = ContinuityRelay.parseSnapshot(JsonParser.parseString("{}").asJsonObject)
        assertFalse(empty.hasActionableItems)
        assertEquals(ContinuitySnapshot.SCHEMA, empty.schema)
    }

    @Test
    fun buildsDecisionAndHandoffCommandArguments() {
        val decideArgs = ContinuityRelay.buildDecisionArgs(" apr_1 ", true, " LGTM ")
        assertEquals("apr_1", decideArgs["approval_id"])
        assertEquals(true, decideArgs["approved"])
        assertEquals("LGTM", decideArgs["reason"])

        val decideMinimal = ContinuityRelay.buildDecisionArgs("apr_2", false)
        assertFalse(decideMinimal.containsKey("reason"))

        val handoffArgs = ContinuityRelay.buildHandoffArgs(
            runId = "run-9",
            title = "Continue Review",
            targetDevice = "desktop-1",
            summary = "Inspect diff",
            route = "/workspace/projects",
        )
        assertEquals("run-9", handoffArgs["run_id"])
        assertEquals("desktop-1", handoffArgs["target_device"])
        assertEquals("/workspace/projects", handoffArgs["route"])
    }
}
