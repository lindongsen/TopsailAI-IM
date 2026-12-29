Feature: Local im_web channel
  The im_web channel is a bridge client beside the listener: it shows bridge
  records with endpoint provenance and lets the operator type one message into
  the listener's own inbound intake. It does not copy that text to WeChat, never
  owns the bot token, and never shows who is talking to the bot.

  Scenario: The page shows the message the bridge received
    Given the bridge is running with an allowlist of the operator
    And the im_web channel is running against the bridge socket
    When the operator sends the text "hello from wechat"
    And the page asks for the recent messages
    Then the page shows "hello from wechat"
    And the page shows no user id

  Scenario: A message typed on the web reaches only the default agent endpoint
    Given the bridge is running with an allowlist of the operator
    And the im_web channel is running against the bridge socket
    When the operator types "hello from the web" on the page
    Then the agent receives exactly "hello from the web"
    And the text is not copied to the operator's WeChat

  Scenario: A foreign Host header is refused
    Given the bridge is running with an allowlist of the operator
    And the im_web channel is running against the bridge socket
    When a page on another origin asks for the recent messages
    Then the im_web channel refuses the request

  Scenario: The channel refuses to send when no operator is configured
    Given the bridge is running
    And the im_web channel is running without an operator
    When the operator types "hello from the web" on the page
    Then the im_web channel refuses the send
    And the agent receives nothing

  Scenario: A screenshot uploaded on the page is sent to the operator
    Given the bridge is running with an allowlist of the operator
    And the operator has just sent a message
    And the im_web channel is running against the bridge socket
    When the operator uploads the image "shot.png" on the page
    Then the image is sent to the operator
    And the uploaded file is kept for the page to show
    And the page serves the uploaded image by its message id

  Scenario: The page asks for one page of messages
    Given the bridge is running with an allowlist of the operator
    And the im_web channel is running against the bridge socket
    When the operator sends the text "first message"
    And the operator sends the text "second message"
    And the page asks for the recent messages with limit 1
    Then the page shows exactly 1 message
    And the page shows "second message"
