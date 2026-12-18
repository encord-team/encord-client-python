# Workflow V3

`project.workflow_v3` lets you interact with the workflow of a project, including inspecting
the workflow and retrieving and submitting tasks. Availability depends on the project;
check `project.has_workflow_v3` before using it. The older workflow interface is
available through `project.workflow`.

A **stage** is a step in the workflow; **pathways** connect stages. A **task**
represents one visit to a stage, and its **target** identifies the data being
worked on. The same target can have several tasks, each with a different task ID.
Typically, one is active and the others represent historical visits.

Start with an authenticated [`user_client`](../../README.md#getting-started).

## Create a project

```python
project_id = user_client.create_project_v3(project_title="Road scenes", dataset_hashes=[dataset_id])
project = user_client.get_project(project_id)
```

Workflow V3 project creation must be enabled for your workspace.
Omit `dataset_hashes` to start without data and `ontology_hash` to create an empty ontology.

## Find and process work

This example retrieves tasks from an External stage, runs your own processing function
(`process_data`), and then submits them down a given pathway:

```python
from encord.workflow_v3 import DataUnitTarget, ExternalStage, TaskStatus

project = user_client.get_project("YOUR_PROJECT_ID")
if not project.has_workflow_v3:
    raise ValueError("Workflow V3 is not available for this project.")

workflow = project.workflow_v3
external = workflow.get_stage(name="External processing", type_=ExternalStage)

for task in external.get_tasks(statuses=[TaskStatus.ENTERED]):
    if isinstance(task.target, DataUnitTarget):
        process_data(task.target.data_hash)
        task.submit(pathway_name="Continue")
```

External submission requires project management access. Reading a task doesn't
necessarily mean you can submit it.

Select a pathway by exact, case-sensitive `pathway_name` or by `pathway_id`,
not both. Use an ID if pathway names are duplicated. You can omit both when the
stage has exactly one outgoing pathway. Adding another pathway will then cause
submissions without an explicit pathway to fail.

### Inspect the workflow and find tasks

`workflow.stages` includes every stage in the current workflow, including Start,
routers, and terminals. Each stage's `pathways` lists the routes out of that stage,
and `settings` lets you read the configuration exposed by the SDK.
`workflow.pathways` contains all connections.

The workflow is loaded with the project. If it changes in Encord, call
`project.refetch_data()` and read `project.workflow_v3` again to see the changes.

`stage.get_tasks()` returns the current work you are allowed to see, including
tasks still entering a stage, failed tasks, and work that has reached a terminal
stage. Tasks are fetched as you iterate; reading them does not assign them.
The queue can change while you read it, so a returned task may already
have finished. Use `statuses` and `sort` to filter and order tasks; terminal
stages accept neither. Use `workflow.get_task(id=task_id)` to fetch one task,
including a past visit to a stage.

A task can target a whole data unit, a slice, a group subset, a dataset, or a
dataset subset. Dataset and dataset-subset targets have no data hash or data
title. Retrieve labels, media, and subset contents separately.

Filters combine with AND. For the list filters below, pass 1 to 100 values.
Any value in the list can match.

| Filter | What it matches |
| --- | --- |
| `data_hashes` | The target's data hash. A video hash also matches slices, and a group hash also matches subsets of that group. |
| `dataset_hashes` | The target's dataset hash, including whole datasets and dataset subsets. |
| `data_title` | A literal, case-insensitive substring of the data title. Use at least four consecutive letters or digits. |
| `assignee_emails` or `assignee_ids` | The current assignee on Annotation, Review, or Skip stages. Use one of these filters per call. |

A file's hash does not match subsets that merely contain the file.

Unknown and disabled accounts are skipped when filtering by email. If none
of the emails resolve, the result is empty. Filtering for work assigned to a
disabled account requires a known user ID passed in `assignee_ids`.

### Load labels for a task

For a whole data unit, use the task’s data hash and label branch to load its labels.
The task reports `"main"` for the main branch and its own branch name for a
training attempt.

```python
task = workflow.get_task(id=task_id)
if isinstance(task.target, DataUnitTarget) and task.label_branch_name is not None:
    rows = project.list_label_rows_v2(
        data_hashes=[task.target.data_hash],
        branch_name=task.label_branch_name,
    )
    row = next(row for row in rows if row.dataset_hash == task.target.dataset_hash)
    row.initialise_labels()
```

When present, `row.workflow_graph_node` and `row.task_uuid` describe the current
task on the listed branch. Set `include_workflow_graph_node=False` to omit both.
Use `workflow.get_task(id=row.task_uuid)` to fetch the task. List the row
again after the task moves to refresh the stage and task ID.

List label rows by data hash and a single branch. The listing method does not
accept label hashes on Workflow V3 projects. To find work by stage or
status, start with `stage.get_tasks()` and use the tasks to load their labels.

Use `data_title_eq` for an exact title or `data_title_like` for a SQL `LIKE` pattern.
`edited_after` and `edited_before` match saved labels on the selected branch.

## Annotation and Review work

Annotation and Review tasks support assignment by email, release, and submission.
Use `AnnotationStage` or `ReviewStage` to select the stage. The example below
handles whole data units and assumes project management access:

```python
from encord.workflow_v3 import AnnotationStage

annotation = workflow.get_stage(name="Annotate", type_=AnnotationStage)
task = next(annotation.get_tasks(statuses=[TaskStatus.ENTERED]), None)
if task is not None and isinstance(task.target, DataUnitTarget):
    task.assign("annotator@example.com")
    save_labels(task.target)
    task.submit(pathway_name="Send to review", comment="Annotation complete")
```

In this example, `save_labels(target)` is your own function using the label APIs.
Submitting the task does not save its labels. Submitting a Review task chooses
where work goes next without approving or rejecting individual labels. The
pathway's rules can prevent submission until required reviews are complete.

Without project management access, you can assign tasks only to yourself and
must hold the assignment before submitting. The assigned user must be eligible
to work on the target.

`task.release()` releases the current assignment without moving the
task. It requires project management access and acts on whoever is assigned when
the request is processed. The assignment's `assigned_to` and `assigned_by` fields
contain user IDs, not emails; `assign()` accepts an eligible user's email.

### Reviewing labels

`task.get_label_reviews()` fetches all reviews for the task when iteration starts.
Single-review methods send one request each. For bulk work, use
`task.decide_label_reviews()` to apply a batch atomically to one task.

```python
from encord.workflow_v3 import ApproveLabelReview, RejectLabelReview

result = task.decide_label_reviews([
    ApproveLabelReview(good_review),
    RejectLabelReview(bad_review, comment="Wrong class"),
])
```

New rejection threads cover the whole label by default. Use `FrameRanges` to
limit a new thread to specific frames. Existing threads reopen at their
original location. For issue tags, use `tag.uuid` from `project.get_issue_tags()`.

`review.mark_missing()` reopens a resolved missing-label report. Use
`MarkLabelReviewMissing(review)` in a batch. If the decision is already
`MISSING`, add feedback to the existing issue thread.

Check `result.task_submitted` before calling `task.submit()`. A decision can
submit the task automatically. Review snapshots keep their original decisions,
so fetch the reviews again after a change or a conflict.

## Task issues

For a task on a whole data unit or data group, use `task.issues` to list,
create, and delete issues on the task's label branch, including consensus
and training branches. Each issue stays visible on later tasks on the same
data unit and branch.

```python
task.issues.add_file_issue("Check the labels near the start.", issue_tags=[])
for issue in task.issues.list():
    print(issue.uuid, issue.comments[0].content)
```

Use the other `add_*_issue()` methods to attach issues to frames, coordinates,
or annotations.

`task.issues.delete(issue_ids)` checks the task's data unit, branch, and
delete permissions for every issue before deleting the batch.

## Manage tasks

Project managers can set priority on live tasks from `0` to `1`. The queue
shows higher-priority tasks first by default. Use
`task.set_priority(0.8)` for one task or
`workflow.set_task_priorities(tasks, priority=0.8)` for a batch.
Use `workflow.assign_tasks(manual_tasks, assignee="annotator@example.com")`
to assign a batch of manual tasks to one eligible user.

Move live tasks or tasks resting at a terminal stage using the destination
stage ID. Start is reserved for data ingestion.

```python
review = workflow.get_stage(name="Review")
new_task_id = task.move(destination_stage_id=review.id)
```

The destination's assignment rule applies by default. For a manual stage,
supply `assignee` with an email address or use `unassigned=True`.
For a batch, use `workflow.move_tasks(tasks, destination_stage_id=review.id)`.
The result maps each original ID to its new ID at the requested stage.
If you move to a router, that ID belongs to the completed router task.
The work has already routed onward.
If you plan to act on the new task, fetch it by ID first and check its status.
It may still be entering the stage or have failed to enter.

To complete work administratively, move it to a Complete stage. To reopen
work at Complete, move it to a stage where work can resume, such as
Annotation or Review.
Use submission for work that should follow the stage's pathways and rules.

Priority updates, moves, and bulk assignments require project management
access and accept up to 500 tasks per request.

## Task batches and outcomes

Use `stage.submit_tasks(prepared_tasks, pathway_name="Continue")` to submit
prepared tasks from the same stage through one pathway. Use
`workflow.release_tasks(manual_tasks)` to release Annotation, Review, and Skip tasks
across stages in the same project. If any task fails, the whole batch is rejected.
Empty batches raise `ValueError`; batches exceeding the server's size limit raise
`InvalidArgumentsError`.

Task actions leave the task objects you already have unchanged. To see the latest
state, use `workflow.get_task(id=task.id)` or pass the new ID after a move.

If a task is no longer available for an action, you may receive `StaleTaskError`.
Permission, validation, and not-found failures use the standard SDK exceptions.
The SDK does not automatically retry actions after sending them. If the response
is lost, the action may still have succeeded: check the task before deciding
whether to retry. A stale-task error alone does not prove that an earlier action
succeeded.
