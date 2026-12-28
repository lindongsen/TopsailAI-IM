Feature: Bridge records on the im_web page
  The im_web page observes arrival-ordered bridge records with provenance labels.
  Reading a record is not a second delivery, and the page carries no user id.

  Scenario: A reply sent to WeChat appears as a bridge record
    Given a bridge running with an allowlist of the operator
    And the operator has messaged the bot
    And a im_web channel running against the bridge socket
    When the agent sends the final answer "here is the result"
    And the page reads the recent messages
    Then the page shows "here is the result" from "agent" to "user_wechat"
    And the page shows no user id

  Scenario: A message typed on the page appears as an inbound bridge record
    Given a bridge running with an allowlist of the operator
    And a im_web channel running against the bridge socket
    When the operator types "hello from the web" on the page
    And the page reads the recent messages
    Then the page shows "hello from the web" from "im_web" to "agent"
