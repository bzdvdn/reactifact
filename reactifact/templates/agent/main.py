"""A minimal reactifact agent: one typed node, no web, no API key.

Run it with the CLI (and get a trace):

    reactifact run main:flow "hello"

Or directly:

    python main.py
"""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow(name="agent")
question = flow.input(Question)
answer_node = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(answer_node)


if __name__ == "__main__":
    result = flow.run(Question(text="hello from reactifact"))
    print(result.latest(Answer).data.text)
